// The model worker is a single-use process. The SDK and bundled DCAP library
// use global fetch, so it is replaced only in the executable entry point.
import { BlockList, isIP } from "node:net";
import { lookup } from "node:dns";
import { request } from "node:https";
import { channel } from "node:diagnostics_channel";

const api = "https://cloud-api.near.ai";
const kds = "https://kdsintf.amd.com";
const nras = "https://nras.attestation.nvidia.com";
const pcs = new Set([
  "https://api.trustedservices.intel.com",
  "https://pccs.phala.network",
]);
const networkError = () => Error("network policy denied");
let denied = false;
function deny(): never {
  denied = true;
  throw networkError();
}
export const networkDenied = () => denied;

const blocked = new BlockList();
for (const cidr of [
  "0.0.0.0/8",
  "10.0.0.0/8",
  "100.64.0.0/10",
  "127.0.0.0/8",
  "169.254.0.0/16",
  "172.16.0.0/12",
  "192.0.0.0/24",
  "192.0.2.0/24",
  "192.88.99.0/24",
  "192.168.0.0/16",
  "198.18.0.0/15",
  "198.51.100.0/24",
  "203.0.113.0/24",
  "224.0.0.0/3",
  "2001::/23",
  "2001:db8::/32",
  "2002::/16",
  "3fff::/20",
]) {
  const [address, bits] = cidr.split("/");
  blocked.addSubnet(
    address,
    Number(bits),
    isIP(address) === 4 ? "ipv4" : "ipv6",
  );
}
const globalV6 = new BlockList();
globalV6.addSubnet("2000::", 3, "ipv6");
type Address = { address: string; family: number };

export function filterAddresses(answers: Address[]) {
  if (!answers.length) deny();
  for (const { address, family } of answers) {
    if (
      (family !== 4 && family !== 6) ||
      family !== isIP(address) ||
      address.includes("%") ||
      (family === 6 && !globalV6.check(address, "ipv6")) ||
      blocked.check(address, family === 4 ? "ipv4" : "ipv6")
    )
      deny();
  }
  return answers;
}

// Pass the vetted numeric answers to Node, retaining the hostname for SNI,
// certificate validation and the independent attested gateway pin.
export function publicLookup(
  host: string,
  options: { all?: boolean },
  cb: Function,
) {
  lookup(host, { all: true }, (err, answers) => {
    if (err) return cb(err);
    try {
      filterAddresses(answers);
    } catch (e) {
      return cb(e);
    }
    if (options.all) return cb(null, answers);
    cb(null, answers[0].address, answers[0].family);
  });
}

function destination(input: URL | string) {
  const url = new URL(input);
  if (url.username || url.password || url.hash || url.protocol !== "https:")
    deny();
  return url;
}

export function providerEndpoint(input: URL | string, method: string) {
  const url = destination(input);
  if (url.origin !== api) deny();
  if (
    method === "POST" &&
    url.pathname === "/v1/chat/completions" &&
    !url.search
  )
    return url;
  if (
    method === "GET" &&
    /^\/v1\/signature\/[a-zA-Z0-9._~-]{1,512}$/.test(url.pathname) &&
    url.search === "?signing_algo=ed25519"
  )
    return url;
  deny();
}

export function evidenceEndpoint(
  input: URL | string,
  init: RequestInit,
  model: string,
) {
  const url = destination(input);
  const path = url.pathname + url.search;
  const method = init.method ?? "GET";
  const headers = new Headers(init.headers);
  for (const [key, value] of headers) {
    if (
      !(
        (key === "accept" || key === "content-type") &&
        value === "application/json"
      ) &&
      !(key === "x-no-aliasing" && value === "true")
    )
      deny();
  }
  if (
    method === "POST" &&
    url.origin === nras &&
    path === "/v3/attest/gpu" &&
    typeof init.body === "string" &&
    Buffer.byteLength(init.body) <= 8 * 1024 ** 2
  )
    return url;
  if (method !== "GET" || init.body != null) deny();
  if (url.origin === api && url.pathname === "/v1/attestation/report") {
    const nonce = url.searchParams.get("nonce") ?? "";
    const expected = new URLSearchParams({
      model,
      provider: "near",
      signing_algo: "ed25519",
      include_tls_fingerprint: "true",
      nonce,
    });
    if (/^[0-9a-f]{64}$/.test(nonce) && url.search === "?" + expected)
      return url;
  }
  if (url.origin === nras && path === "/.well-known/jwks.json") return url;
  if (
    url.origin === kds &&
    (/^\/vcek\/v1\/Turin\/(crl|cert_chain)$/.test(path) ||
      /^\/vcek\/v1\/Turin\/(?:[a-f0-9]{16}|[a-f0-9]{64}|[a-f0-9]{128})\?fmcSPL=\d{1,3}&blSPL=\d{1,3}&teeSPL=\d{1,3}&snpSPL=\d{1,3}&ucodeSPL=\d{1,3}$/i.test(
        path,
      ))
  )
    return url;
  if (
    pcs.has(url.origin) &&
    (/^\/sgx\/certification\/v4\/(rootcacrl|pckcrl\?ca=(processor|platform)&encoding=der)$/.test(
      path,
    ) ||
      /^\/(sgx|tdx)\/certification\/v4\/(tcb\?fmspc=[A-F0-9]{12}|qe\/identity\?update=standard)$/.test(
        path,
      ) ||
      /^\/sgx\/certification\/v4\/pckcert\?qeid=[A-F0-9]{32}&encrypted_ppid=[A-F0-9]{512,768}&cpusvn=[A-F0-9]{32}&pcesvn=[A-F0-9]{4}&pceid=[A-F0-9]{4}$/.test(
        path,
      ))
  )
    return url;
  if (
    url.href ===
    "https://certificates.trustedservices.intel.com/IntelSGXRootCA.der"
  )
    return url;
  deny();
}

export function setupEvidenceTransport(model: string) {
  if (
    Object.keys(process.env).some(
      (key) =>
        /^(?:http_proxy|https_proxy|all_proxy|node_use_env_proxy)$/i.test(
          key,
        ) && process.env[key],
    )
  )
    deny();
  // Never pass a Request object, custom agent, proxy, auth or redirect option
  // to the transport. Consume only the small API used by the SDK.
  globalThis.fetch = async (input, init = {}) => {
    if (!(input instanceof URL) && typeof input !== "string") deny();
    const url = evidenceEndpoint(input, init, model);
    const headers = Object.fromEntries(new Headers(init.headers));
    const limit = AbortSignal.timeout(30000);
    const signal = init.signal ? AbortSignal.any([limit, init.signal]) : limit;
    return new Promise<Response>((resolve, reject) => {
      const req = request(
        url,
        {
          method: init.method ?? "GET",
          agent: false,
          lookup: publicLookup,
          signal,
          headers: { ...headers, "accept-encoding": "identity" },
        },
        (res) => {
          const status = res.statusCode ?? 0;
          if (url.origin === kds && status === 429) {
            channel("cell:kds:limit").publish(res.rawHeaders);
          }
          const chunks: Buffer[] = [];
          let size = 0;
          res.on("error", reject);
          if (status >= 300 && status < 400) {
            res.destroy();
            denied = true;
            reject(networkError());
            return;
          }
          res.on("data", (chunk: Buffer) => {
            size += chunk.length;
            if (size > 16 * 1024 ** 2)
              res.destroy(Error("oversized collateral"));
            else chunks.push(chunk);
          });
          res.on("end", () => {
            try {
              resolve(
                new Response(Buffer.concat(chunks), {
                  status,
                  headers: res.headers as Record<string, string>,
                }),
              );
            } catch (error) {
              reject(error);
            }
          });
        },
      );
      req.on("error", reject);
      req.end(init.body);
    });
  };
}
