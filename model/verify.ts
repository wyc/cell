// Pure verification logic for NEAR AI Cloud TEE evidence and response
// receipts. No OpenCode imports, so it can be tested with plain Node.
//
// Anchors of trust:
//   - Intel DCAP for the gateway, Intel TDX or AMD SEV-SNP for the model.
//     See locked.mjs for deployment policy and dstack.ts for SDK checks.
//   - NVIDIA NRAS JWT, verified against NVIDIA's published JWKS
//   - The attested signing key, bound into the quote's report_data
//   - The live TLS certificate on the gateway connection

import {
  createHash,
  createPublicKey,
  randomBytes,
  verify as verifySignature,
  X509Certificate,
} from "node:crypto";
import { connect } from "node:tls";
import { publicLookup } from "./network.ts";
import { DstackError, verifyDstack } from "./dstack.ts";

export const DEFAULT_API = "https://cloud-api.near.ai";
export const NRAS = "https://nras.attestation.nvidia.com";

export type Algo = "ed25519" | "ecdsa";

export interface AttestOptions {
  model: string;
  api?: string;
  algo?: Algo;
  pinnedComposeHashes?: string[];
  /** Throw to reject a verified replica and continue to the next one. */
  checkCandidate?: (evidence: Attested) => void;
  nonce?: Buffer;
  timeoutMs?: number;
  /** Set false to skip the live TLS check (tests, offline). */
  checkTls?: boolean;
  /** Verify the Intel DCAP signature chain and TCB. */
  dcap?: boolean | "pccs" | "intel";
  /** Accepted TCB statuses. Defaults to UpToDate, OutOfDate, TDRelaunchAdvised. */
  tcbStatuses?: string[];
  /** Override the PCCS URL when dcap is "pccs". */
  pccsUrl?: string;
  fetch?: typeof fetch;
}

export interface Attested {
  model: string;
  signer: string;
  algo: Algo;
  composeHash: string;
  osImageHash?: string;
  quoteVersion?: number;
  platform?: "dstack-snp" | "dstack-tdx";
  launchHash: string;
  nonce: string;
  gateway: {
    tcb: string;
    signer: string;
    composeHash: string;
    tlsFingerprint: string;
    quoteVersion: number;
    launchHash: string;
  };
  gpu: { verified: boolean; devices: number; arch: string[] };
  tcb?: string;
  advisories?: string[];
  /** True when the evidence came from a persisted cache or artifact. */
  cached?: boolean;
  at: number;
}

export interface Receipt {
  text: string;
  signature: string;
  signing_address: string;
  signing_algo: string;
  signature_kind: string;
  error_code?: string;
  message?: string;
}

const sha256 = (data: Uint8Array) => createHash("sha256").update(data).digest();
const sha384 = (data: Uint8Array) => createHash("sha384").update(data).digest();
export const hex = (b: Uint8Array) => Buffer.from(b).toString("hex");

// Ed25519 SPKI prefix, so a raw 32-byte key becomes a KeyObject.
const ED25519_SPKI = Buffer.from("302a300506032b6570032100", "hex");
const ed25519Key = (rawHex: string) =>
  createPublicKey({
    key: Buffer.concat([ED25519_SPKI, Buffer.from(rawHex, "hex")]),
    format: "der",
    type: "spki",
  });

function normalizeEvents(events: unknown): any[] {
  if (Array.isArray(events)) return events;
  if (typeof events === "string") {
    try {
      const parsed = JSON.parse(events);
      return Array.isArray(parsed) ? parsed : [];
    } catch {
      return [];
    }
  }
  return [];
}

// Discovery returns only a fixed exit code. Keep in sync with
// discovery_error in bin/cell_assurance.py. Never relay external error text.
type Target = "gateway" | "model";

export class EvidenceError extends Error {
  readonly discoveryCode: number;

  constructor(target: Target, reason: number) {
    super(target + " evidence rejected");
    this.discoveryCode = (target === "gateway" ? 40 : 60) + reason;
  }
}

async function parseTd(target: Target, quoteHex: string) {
  if (
    typeof quoteHex !== "string" ||
    quoteHex.length % 2 ||
    !/^[a-f0-9]+$/i.test(quoteHex)
  )
    throw new EvidenceError(target, 0);
  const raw = Buffer.from(quoteHex, "hex");
  if (raw.length < 48) throw new EvidenceError(target, 0);
  const version = raw.readUInt16LE(0);
  if (version !== 4 && version !== 5) throw new EvidenceError(target, 18);
  if (raw.readUInt16LE(2) !== 2 || raw.readUInt32LE(4) !== 0x81)
    throw new EvidenceError(target, 19);

  // Parse with the very same DCAP library that checks the signature below.
  // A v5 quote has a six-byte type/size descriptor before the report.
  const { Quote } = await import("./dcap.bundle.js");
  let quote;
  try {
    quote = Quote.parse(raw);
  } catch {
    throw new EvidenceError(target, 0);
  }
  const td = quote.report.asTd10();
  const end = quote.signedLength();
  const declared = end + 4 + raw.readUInt32LE(end);
  if (!td) throw new EvidenceError(target, 0);
  if (declared !== raw.length) {
    // NEAR's v4 buffer has exactly 70 trailing zeros. The certificate
    // chain is variable-length, so check the decoded boundaries instead
    // of pinning a particular total size. DCAP gets the untouched buffer.
    const auth = quote.authData.data;
    const qe = auth.qeReportData;
    const certHeader = 6; // u16 type, u32 size
    if (
      version !== 4 ||
      raw.length !== declared + 70 ||
      raw.subarray(declared).some((byte) => byte !== 0) ||
      auth.certificationData.certType !== 6 ||
      qe.certificationData.certType !== 5 ||
      !qe.certificationData.body.length ||
      declared !==
        end +
          4 +
          auth.ecdsaSignature.length +
          auth.ecdsaAttestationKey.length +
          certHeader +
          auth.certificationData.body.length ||
      auth.certificationData.body.length !==
        qe.qeReport.length +
          qe.qeReportSignature.length +
          2 +
          qe.qeAuthData.length +
          certHeader +
          qe.certificationData.body.length
    )
      throw new EvidenceError(target, 0);
  }
  if ((td.tdAttributes[0] & 1) !== 0) throw new EvidenceError(target, 1);
  // Leave v4 approvals byte-for-byte intact. For v5 bind the body type,
  // length and all extension fields. RTMR3 and REPORTDATA vary per run
  // and are checked above. Never rewrite the bytes supplied to DCAP.
  const launch =
    version === 4
      ? raw.subarray(48, 520)
      : Buffer.concat([
          Buffer.from("cell-tdx-quote-v5\0"),
          raw.subarray(48, 54 + 472),
          raw.subarray(54 + 584, end),
        ]);
  return {
    raw,
    version,
    td,
    launchHash: hex(sha256(launch)),
  };
}

async function checkQuote(
  target: Target,
  quoteHex: string,
  nonce: Buffer,
  signer: Buffer,
  tlsFingerprint: Buffer,
  events: any[] | string,
) {
  const { td, raw, version, launchHash } = await parseTd(target, quoteHex);
  const reportData = Buffer.from(td.reportData);
  if (!reportData.subarray(32).equals(nonce))
    throw new EvidenceError(target, 2);
  const want = sha256(Buffer.concat([signer, tlsFingerprint]));
  if (!reportData.subarray(0, 32).equals(want))
    throw new EvidenceError(target, 3);

  // RTMR3 replay: sha384(event_type_le4 || ':' || event || ':' || payload), chained.
  let rtmr = Buffer.alloc(48);
  for (const e of normalizeEvents(events)) {
    if (e.imr !== 3) continue;
    const type = Buffer.alloc(4);
    type.writeUInt32LE(e.event_type);
    const digest = sha384(
      Buffer.concat([
        type,
        Buffer.from(":"),
        Buffer.from(e.event ?? ""),
        Buffer.from(":"),
        Buffer.from(e.event_payload ?? "", "hex"),
      ]),
    );
    if (e.digest && e.digest !== hex(digest))
      throw new EvidenceError(target, 4);
    rtmr = sha384(Buffer.concat([rtmr, digest]));
  }
  if (!rtmr.equals(td.rtMr3)) throw new EvidenceError(target, 4);

  return { raw, version, launchHash, config: Buffer.from(td.mrConfigId) };
}

function checkConfig(
  target: Target,
  config: Buffer,
  appCompose: string,
): string {
  if (config[0] !== 1 || config.subarray(33).some((b) => b !== 0))
    throw new EvidenceError(target, 5);
  const hash = sha256(Buffer.from(appCompose));
  if (!config.subarray(1, 33).equals(hash)) throw new EvidenceError(target, 6);
  return hex(hash);
}

async function checkGpu(
  payloadJson: string,
  nonce: string,
  f: typeof fetch,
): Promise<{ devices: number; arch: string[] }> {
  const payload = JSON.parse(payloadJson);
  if (String(payload.nonce).toLowerCase() !== nonce.toLowerCase())
    throw new Error("GPU nonce mismatch");

  const res = await f(`${NRAS}/v3/attest/gpu`, {
    method: "POST",
    headers: { "content-type": "application/json", accept: "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(`NRAS ${res.status}`);
  const body = (await res.json()) as unknown;
  const entry = Array.isArray(body) ? (body[0] as [string, string]) : undefined;
  if (!entry || entry[0] !== "JWT") throw new Error("no NRAS JWT");

  const [head64, pay64, sig64] = entry[1].split(".");
  const head = JSON.parse(Buffer.from(head64, "base64url").toString()) as {
    kid: string;
    alg: string;
  };
  if (head.alg !== "ES384") throw new Error("bad NRAS algorithm");
  const claims = JSON.parse(
    Buffer.from(pay64, "base64url").toString(),
  ) as Record<string, unknown>;
  if (typeof claims.exp === "number" && claims.exp * 1000 <= Date.now())
    throw new Error("expired GPU verdict");
  if (claims["x-nvidia-overall-att-result"] !== true)
    throw new Error("NRAS overall result false");
  if (String(claims.eat_nonce).toLowerCase() !== nonce.toLowerCase())
    throw new Error("NRAS nonce mismatch");

  const jwks = (await (await f(`${NRAS}/.well-known/jwks.json`)).json()) as {
    keys: any[];
  };
  const jwk = jwks.keys.find((k) => k.kid === head.kid);
  if (!jwk) throw new Error("NRAS kid not found");
  const key = await crypto.subtle.importKey(
    "jwk",
    jwk,
    { name: "ECDSA", namedCurve: "P-384" },
    false,
    ["verify"],
  );
  const ok = await crypto.subtle.verify(
    { name: "ECDSA", hash: "SHA-384" },
    key,
    Buffer.from(sig64, "base64url"),
    Buffer.from(`${head64}.${pay64}`),
  );
  if (!ok) throw new Error("NRAS JWT signature invalid");

  const arch = [
    ...new Set(
      (payload.evidence_list ?? payload.evidence ?? [])
        .map((e: any) => e.arch)
        .filter(Boolean),
    ),
  ] as string[];
  return {
    devices: (payload.evidence_list ?? payload.evidence ?? []).length,
    arch,
  };
}

async function dcapCheck(
  target: Target,
  quote: Uint8Array,
  allowed: string[],
  mode: "pccs" | "intel",
  pccsUrl?: string,
) {
  // Bundled separately so the 955 KB verifier only loads when enabled.
  const mod: any = await import("./dcap.bundle.js");
  const url =
    pccsUrl ?? (mode === "intel" ? mod.INTEL_PCS_URL : mod.PHALA_PCCS_URL);
  let result;
  try {
    result = await mod.getCollateralAndVerify(quote, url);
  } catch (err) {
    const network =
      err instanceof Error &&
      (err.message === "fetch failed" || err.name === "TimeoutError");
    throw new EvidenceError(target, network ? 7 : 8);
  }
  const status = String(result.status);
  if (!allowed.includes(status)) {
    const known = [
      "OutOfDate",
      "ConfigurationNeeded",
      "SWHardeningNeeded",
      "ConfigurationAndSWHardeningNeeded",
      "OutOfDateConfigurationNeeded",
      "TDRelaunchAdvised",
      "TDRelaunchAdvisedConfigurationNeeded",
      "Revoked",
    ];
    // Unknown statuses map to reason 9 and always fail closed.
    throw new EvidenceError(target, 10 + known.indexOf(status));
  }
  return {
    status,
    advisories: (result.advisory_ids ?? []) as string[],
  };
}

async function gatewaySpki(host: string): Promise<Buffer> {
  return new Promise((resolve, reject) => {
    const socket = connect({
      host,
      port: 443,
      servername: host,
      lookup: publicLookup,
      timeout: 10_000,
    });
    socket.once("secureConnect", () => {
      try {
        const cert = new X509Certificate(socket.getPeerCertificate().raw);
        resolve(sha256(cert.publicKey.export({ type: "spki", format: "der" })));
      } finally {
        socket.end();
      }
    });
    socket.once("timeout", () => socket.destroy(new Error("TLS timeout")));
    socket.once("error", reject);
  });
}

async function verifyStandalone(
  m: any,
  nonce: Buffer,
  opts: AttestOptions,
  f: typeof fetch,
) {
  const mq = await checkQuote(
    "model",
    m.intel_quote,
    nonce,
    Buffer.from(m.signing_address, "hex"),
    Buffer.from(m.tls_cert_fingerprint, "hex"),
    m.info?.tcb_info?.event_log ?? m.event_log ?? [],
  );
  const composeHash = checkConfig(
    "model",
    mq.config,
    m.info.tcb_info.app_compose,
  );
  if (!m.nvidia_payload) throw new Error("missing GPU evidence");

  // Every candidate must pass the full chain on its own. A rejected
  // replica cannot lend its key, GPU verdict or measurements to another.
  const tcb = opts.dcap
    ? await dcapCheck(
        "model",
        mq.raw,
        opts.tcbStatuses ?? ["UpToDate", "OutOfDate", "TDRelaunchAdvised"],
        opts.dcap === "intel" ? "intel" : "pccs",
        opts.pccsUrl,
      )
    : undefined;
  const gpu = await checkGpu(m.nvidia_payload, hex(nonce), f);
  return {
    tcb: tcb?.status,
    advisories: tcb?.advisories,
    signer: m.signing_address,
    composeHash,
    quoteVersion: mq.version,
    launchHash: mq.launchHash,
    osImageHash: m.info.tcb_info.os_image_hash,
    gpu: { verified: true, ...gpu },
  };
}

export async function attest(opts: AttestOptions): Promise<Attested> {
  const api = (opts.api ?? DEFAULT_API).replace(/\/+$/, "");
  const algo = opts.algo ?? "ed25519";
  const nonce = opts.nonce ?? randomBytes(32);
  const f = opts.fetch ?? fetch;
  const signal = AbortSignal.timeout(opts.timeoutMs ?? 30_000);

  const url = new URL(`${api}/v1/attestation/report`);
  url.searchParams.set("model", opts.model);
  url.searchParams.set("provider", "near");
  url.searchParams.set("signing_algo", algo);
  url.searchParams.set("include_tls_fingerprint", "true");
  url.searchParams.set("nonce", hex(nonce));

  const res = await f(url, {
    redirect: "error",
    signal,
    headers: { accept: "application/json", "x-no-aliasing": "true" },
  });
  if (!res.ok) throw new Error(`attestation ${res.status}`);
  const report = (await res.json()) as any;

  const gateway = report.gateway_attestation;
  if (!gateway) throw new Error("no gateway evidence");
  const q = await checkQuote(
    "gateway",
    gateway.intel_quote,
    nonce,
    Buffer.from(gateway.signing_address, "hex"),
    Buffer.from(gateway.tls_cert_fingerprint, "hex"),
    gateway.info?.tcb_info?.event_log ?? gateway.event_log ?? [],
  );
  const gatewayTcb = await dcapCheck("gateway", q.raw, ["UpToDate"], "pccs");
  const gatewayCompose = checkConfig(
    "gateway",
    q.config,
    gateway.info.tcb_info.app_compose,
  );
  if (opts.checkTls !== false) {
    const live = await gatewaySpki(new URL(api).hostname);
    if (hex(live) !== gateway.tls_cert_fingerprint)
      throw new Error("gateway TLS fingerprint mismatch");
  }

  const candidates: any[] = report.model_attestations ?? [];
  if (!candidates.length) throw new Error("no model evidence for this model");

  let lastError: Error | undefined;
  for (const m of candidates) {
    // NEAR makes dstack evidence authoritative when present. Never use
    // a secondary Intel quote to authenticate such a candidate.
    const dstack = m && Object.hasOwn(m, "dstack_attestation");
    if (
      !dstack &&
      (typeof m?.intel_quote !== "string" || !m.intel_quote.length)
    )
      continue;
    try {
      if (m.model_name !== opts.model)
        throw new Error(`model mismatch: ${m.model_name}`);
      if (m.signing_algo !== algo)
        throw new Error(`algo mismatch: ${m.signing_algo}`);
      const verified = dstack
        ? await verifyDstack(m, hex(nonce), (quote) => parseTd("model", quote))
        : await verifyStandalone(m, nonce, opts, f);
      if (
        opts.pinnedComposeHashes?.length &&
        !opts.pinnedComposeHashes.includes(verified.composeHash)
      )
        throw new Error("compose hash not pinned");
      if (!(verified.gpu.devices > 0)) throw new Error("missing GPU devices");
      const evidence: Attested = {
        ...verified,
        model: opts.model,
        algo,
        nonce: hex(nonce),
        gateway: {
          tcb: gatewayTcb.status,
          signer: gateway.signing_address,
          composeHash: gatewayCompose,
          quoteVersion: q.version,
          launchHash: q.launchHash,
          tlsFingerprint: gateway.tls_cert_fingerprint,
        },
        at: Date.now(),
      };
      opts.checkCandidate?.(evidence);
      return evidence;
    } catch (err) {
      // All SNP replicas use the same certificate service. Do not multiply
      // the SDK's own retries after it has exhausted a throttled request.
      if (err instanceof DstackError && err.throttled) throw err;
      lastError = err as Error;
    }
  }
  throw lastError ?? new Error("no model Intel quote");
}

export class ReceiptError extends Error {
  constructor(readonly reason: "format" | "signer" | "coverage" | "signature") {
    super("receipt " + reason);
  }
}

export function verifyReceipt(input: {
  model: string;
  requestBytes: Uint8Array;
  responseBytes: Uint8Array;
  /** Model-serving signer, used for provider_tee receipts. */
  signer: string;
  /** Gateway signer, used for gateway receipts (streamed responses). */
  gatewaySigner: string;
  require?: "provider_tee" | "gateway" | "any";
  receipt: Receipt;
}): void {
  const { receipt } = input;
  if (
    !receipt ||
    typeof receipt !== "object" ||
    "error_code" in receipt ||
    receipt.signing_algo !== "ed25519" ||
    typeof receipt.signing_address !== "string" ||
    typeof receipt.text !== "string" ||
    typeof receipt.signature !== "string"
  )
    throw new ReceiptError("format");

  const required = input.require ?? "any";
  const kind = receipt.signature_kind;
  if (kind !== "provider_tee" && kind !== "gateway")
    throw new ReceiptError("format");
  if (required !== "any" && kind !== required) throw new ReceiptError("signer");

  const [signer, expected] =
    kind === "provider_tee"
      ? [
          input.signer,
          `${input.model}:${hex(sha256(input.requestBytes))}:${hex(sha256(input.responseBytes))}`,
        ]
      : [
          input.gatewaySigner,
          `${hex(sha256(input.requestBytes))}:${hex(sha256(input.responseBytes))}`,
        ];

  if (receipt.signing_address.toLowerCase() !== signer.toLowerCase())
    throw new ReceiptError("signer");
  if (receipt.text !== expected) throw new ReceiptError("coverage");

  const rawSignature = /^[0-9a-f]{128}$/i.test(receipt.signature)
    ? Buffer.from(receipt.signature, "hex")
    : Buffer.from(receipt.signature, "base64");
  const ok = verifySignature(
    null,
    Buffer.from(receipt.text, "utf8"),
    ed25519Key(receipt.signing_address),
    rawSignature,
  );
  if (!ok) throw new ReceiptError("signature");
}

export async function fetchReceipt(input: {
  api?: string;
  completionId: string;
  authorization: string;
  algo?: Algo;
  timeoutMs?: number;
  fetch?: typeof fetch;
}): Promise<Receipt> {
  const api = (input.api ?? DEFAULT_API).replace(/\/+$/, "");
  const f = input.fetch ?? fetch;
  const url = new URL(
    `${api}/v1/signature/${encodeURIComponent(input.completionId)}`,
  );
  url.searchParams.set("signing_algo", input.algo ?? "ed25519");
  const res = await f(url, {
    signal: AbortSignal.timeout(input.timeoutMs ?? 15_000),
    headers: { accept: "application/json", authorization: input.authorization },
  });
  if (!res.ok) throw new Error(`signature ${res.status}`);
  return (await res.json()) as Receipt;
}
