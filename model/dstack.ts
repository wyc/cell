import { createHash } from "node:crypto";
import { channel } from "node:diagnostics_channel";

const digest = (value: string | Buffer) =>
  createHash("sha256").update(value).digest("hex");
const key = (v: unknown) => typeof v === "string" && /^[0-9a-f]{64}$/i.test(v);
type Launch = { version: number; launchHash: string };

// Keep the response body and any SDK diagnostics inside the verifier process.
export class DstackError extends Error {
  constructor(readonly discoveryCode: number) {
    super("dstack verification failed");
  }

  get throttled() {
    return this.discoveryCode >= 87 && this.discoveryCode <= 90;
  }
}

// Only coarse delay codes cross the process boundary. Never persist KDS
// request paths, which can contain hardware identifiers, or response headers.
function retryCode(headers: unknown) {
  let seconds = 60;
  if (Array.isArray(headers)) {
    for (let i = 0; i + 1 < headers.length; i += 2) {
      const name = String(headers[i]).toLowerCase();
      if (name !== "retry-after" && name !== "retry-after-ms") continue;
      const raw = String(headers[i + 1]).trim();
      const delay = name === "retry-after-ms" ? Number(raw) / 1000
        : /^\d+$/.test(raw) ? Number(raw) : (Date.parse(raw) - Date.now()) / 1000;
      if (Number.isFinite(delay)) seconds = Math.max(seconds, delay);
    }
  }
  return seconds <= 60 ? 87 : seconds <= 300 ? 88 : seconds <= 900 ? 89 : 90;
}

export async function verifyDstack(
  m: any,
  nonce: string,
  parseTd: (quote: string) => Promise<Launch>,
) {
  const responses = channel("undici:request:headers");
  let limited = 0;
  const observe = ({ request, response }: any) => {
    if (request?.origin === "https://kdsintf.amd.com" && response?.statusCode === 429)
      limited = Math.max(limited, retryCode(response.headers));
  };
  const limits = channel("cell:kds:limit");
  const observeLimit = (headers: unknown) => {
    limited = Math.max(limited, retryCode(headers));
  };
  limits.subscribe(observeLimit);
  responses.subscribe(observe);
  try {
    return await verify(m, nonce, parseTd);
  } catch (err: any) {
    if (err instanceof DstackError) throw err;
    const code = err?.failure?.code;
    if (code === "quote.collateral_unavailable")
      throw new DstackError(limited || (err.cause?.message === "429" ? 87 : 81));
    if (typeof code === "string" && code.startsWith("binding."))
      throw new DstackError(82);
    if (typeof code === "string" && code.startsWith("gpu."))
      throw new DstackError(83);
    if (code === "policy.tcb_status_not_allowed") throw new DstackError(84);
    throw new DstackError(80);
  } finally {
    limits.unsubscribe(observeLimit);
    responses.unsubscribe(observe);
  }
}

async function verify(
  m: any,
  nonce: string,
  parseTd: (quote: string) => Promise<Launch>,
) {
  if (
    m.signing_algo !== "ed25519" ||
    !key(m.signing_address) ||
    !key(m.signing_public_key) ||
    !key(m.tls_cert_fingerprint) ||
    m.signing_public_key.toLowerCase() !== m.signing_address.toLowerCase() ||
    m.request_nonce !== nonce ||
    m.key_mode !== undefined ||
    typeof m.dstack_attestation !== "string" ||
    m.dstack_attestation.length % 2 ||
    !/^[a-f0-9]+$/i.test(m.dstack_attestation)
  )
    throw new DstackError(82);
  const info = m.info?.tcb_info;
  const appCompose = (typeof info === "string" ? JSON.parse(info) : info)
    ?.app_compose;
  if (!appCompose || typeof appCompose !== "string") throw new DstackError(85);
  if (!m.nvidia_payload || typeof m.nvidia_payload !== "string")
    throw new DstackError(83);
  const payload = JSON.parse(m.nvidia_payload);
  const devices = payload.evidence_list ?? payload.evidence;
  if (!Array.isArray(devices) || !devices.length) throw new DstackError(83);

  const sdk = await import("./near.bundle.mjs");
  if (!sdk.supportedNode) throw new DstackError(86);
  const address = m.signing_address.toLowerCase();
  const spkiFingerprint = m.tls_cert_fingerprint.toLowerCase();
  const cm = m.compose_manager_attestation;
  const report = sdk.modelAttestationFromDstack({
    dstackAttestation: m.dstack_attestation,
    nonce: m.request_nonce,
    signer: { signingAlgo: "ed25519", signingAddress: address },
    signingPublicKey: m.signing_public_key,
    reportedQuoteData: m.report_data,
    nvidiaPayload: m.nvidia_payload,
    appCompose,
    modelName: m.model_name,
    composeManagerAttestation:
      cm === undefined
        ? undefined
        : {
            actions: cm.actions,
            actionsHash: cm.actions_hash,
            nonce: cm.nonce,
            intelQuote: cm.quote,
            eventLog: cm.event_log,
            reportedQuoteData: cm.report_data,
          },
  });
  const tdx = sdk.createTdxQuoteVerifier();
  let launch: Launch | undefined;
  // Cell requests TLS-bound reports. The direct verifier checks that binding
  // on an individual model report. The gateway TLS peer is checked separately.
  const result = await sdk.verifyDirectModelAttestation({
    attestation: { ...report, spkiFingerprint },
    clientBinding: { nonce },
    policy: { acceptedTcbStatuses: ["UpToDate"], gpuEvidence: "required" },
    verifiers: {
      tdxQuote: async (quote: string) => {
        const verified = await tdx(quote);
        // Never derive a model pin from a compose manager quote.
        if (quote !== cm?.quote) launch = await parseTd(quote);
        return verified;
      },
    },
  });
  if (result.tcbStatus !== "UpToDate") throw new DstackError(84);
  if (result.gpuEvidence !== "verified") throw new DstackError(83);
  if (
    result.signer.signingAlgo !== "ed25519" ||
    result.signer.signingAddress !== address ||
    result.signingPublicKey !== address ||
    result.spkiFingerprint !== spkiFingerprint
  )
    throw new DstackError(82);
  const measured = result.deployment.runtimeMeasurements;
  const composeHash = digest(appCompose);
  if (
    result.deployment.appCompose !== appCompose ||
    (measured.composeHash !== undefined && measured.composeHash !== composeHash)
  )
    throw new DstackError(85);
  const snp = measured.snpLaunchMeasurement;
  if (snp !== undefined) {
    if (
      launch ||
      typeof snp !== "string" ||
      !/^[0-9a-f]{96}$/i.test(snp) ||
      /^0+$/.test(snp)
    )
      throw new DstackError(85);
  } else if (!launch) throw new DstackError(85);
  return {
    platform:
      snp !== undefined ? ("dstack-snp" as const) : ("dstack-tdx" as const),
    quoteVersion: launch?.version,
    launchHash:
      launch?.launchHash ??
      digest(
        Buffer.concat([
          Buffer.from("cell-dstack-snp-v1\0"),
          Buffer.from(snp, "hex"),
        ]),
      ),
    signer: result.signer.signingAddress,
    composeHash,
    tcb: result.tcbStatus,
    osImageHash: measured.osImageHash,
    advisories: result.advisoryIds,
    gpu: { verified: true, devices: devices.length, arch: [] },
  };
}
