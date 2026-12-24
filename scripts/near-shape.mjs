// Metadata only. Never print a report, key, nonce, response body or error text.
import { Quote } from "../model/dcap.bundle.js";
import { DEFAULT_API, attest } from "../model/wire.mjs";
import { inspectDeployment, discoveryFailure } from "../model/locked.mjs";
import { pathToFileURL } from "node:url";
import { subscribe, unsubscribe } from "node:diagnostics_channel";

// The SDK fetches its own collateral. Never log a path (AMD chip ID),
// headers, error text, or an origin supplied by a report.
const services = new Map([
    ["https://kdsintf.amd.com", "AMD KDS"],
    ["https://api.trustedservices.intel.com", "Intel PCS"],
    ["https://pccs.phala.network", "Phala PCCS"],
    ["https://nras.attestation.nvidia.com", "NVIDIA NRAS"],
]);
export function collateralFailure({ request, response, error }) {
    const service = services.get(request?.origin);
    if (!service) return;
    if (error) return service + " transport error";
    const status = response?.statusCode;
    if (Number.isInteger(status) && status >= 300 && status <= 599)
        return service + " HTTP " + status;
}

export function watchVerification(write) {
    const seen = new Set();
    function once(line) {
        if (!seen.has(line)) {
            seen.add(line);
            write(line);
        }
    }
    function started({ request }) {
        const service = services.get(request?.origin);
        if (service) once("Checking " + service + "…");
    }
    function observe(event) {
        const failure = collateralFailure(event);
        if (failure) once("Collateral " + failure);
    }
    subscribe("undici:request:create", started);
    subscribe("undici:request:headers", observe);
    subscribe("undici:request:error", observe);
    return () => {
        unsubscribe("undici:request:create", started);
        unsubscribe("undici:request:headers", observe);
        unsubscribe("undici:request:error", observe);
    };
}

export function shape(input) {
    if (typeof input !== "string" || !input.length) return "missing";
    const hex = input.trim().replace(/^0x/i, "");
    if (!/^[0-9a-f]+$/i.test(hex) || hex.length % 2) return "invalid hex";
    const q = Buffer.from(hex, "hex");
    const fields = [
        hex !== input ? "prefixed or spaced" : "hex",
        q.length + " bytes",
    ];
    if (q.length < 48) return fields.join(", ");
    const v = q.readUInt16LE(0);
    fields.push(
        "v" + v,
        "key " + q.readUInt16LE(2),
        "TEE " + q.readUInt32LE(4),
    );
    if (v === 5 && q.length >= 54)
        fields.push("type " + q.readUInt16LE(48), "body " + q.readUInt32LE(50));
    try {
        const parsed = Quote.parse(q);
        const end = parsed.signedLength();
        const expected = end + 4 + q.readUInt32LE(end);
        fields.push("declared " + expected);
        if (expected < q.length)
            fields.push(
                q.subarray(expected).some((b) => b)
                    ? "nonzero trailer"
                    : "zero padding",
            );
        fields.push(parsed.report.asTd10() ? "TD report" : "non-TD report");
    } catch {
        fields.push("DCAP parse failed");
    }
    return fields.join(", ");
}

// Show the schema of an unexpected candidate without echoing any remote
// strings, including field names outside this list.
export function modelShape(entry, model) {
    if (
        entry?.dstack_attestation === undefined &&
        typeof entry?.intel_quote === "string" &&
        entry.intel_quote.length
    )
        return shape(entry.intel_quote);
    const kind = (v) =>
        v == null
            ? String(v)
            : Array.isArray(v)
              ? "array"
              : v === ""
                ? "empty"
                : typeof v;
    if (kind(entry) !== "object") return "missing, candidate " + kind(entry);
    const fields = [
        "intel_quote " + kind(entry.intel_quote),
        "model " +
            (entry.model_name === model
                ? "match"
                : entry.model_name
                  ? "different"
                  : "missing"),
        "Ed25519 " + (entry.signing_algo === "ed25519"),
    ];
    const known = [
        "dstack_attestation",
        "signing_public_key",
        "request_nonce",
        "report_data",
        "signing_address",
        "tls_cert_fingerprint",
        "nvidia_payload",
        "info",
        "event_log",
        "amd_quote",
        "amd_report",
        "amd_sev_snp",
        "amd_attestation",
        "sev_snp_report",
        "snp_report",
        "tdx_quote",
        "quote",
        "cpu_quote",
        "gpu_quote",
        "tee_type",
        "attestation",
        "attestation_report",
        "report",
        "evidence",
        "error",
        "error_code",
        "status",
    ];
    const found = known.filter((k) => Object.hasOwn(entry, k));
    for (const key of found) fields.push(key + " " + kind(entry[key]));
    const extra = Object.keys(entry).filter(
        (k) =>
            !["intel_quote", "model_name", "signing_algo", ...found].includes(
                k,
            ),
    );
    if (extra.length) fields.push(extra.length + " other fields");
    return fields.join(", ");
}

async function reportFetch(url, init) {
    const res = await fetch(url, init);
    if (
        url instanceof URL &&
        url.origin === DEFAULT_API &&
        url.pathname === "/v1/attestation/report"
    ) {
        console.error("Attestation HTTP", res.status);
        if (res.ok) {
            const data = await res.clone().json();
            console.error(
                "Gateway format (unverified)",
                shape(data?.gateway_attestation?.intel_quote),
            );
            const candidates = data?.model_attestations;
            if (Array.isArray(candidates)) {
                console.error("Model candidates", candidates.length);
                const formats = new Set(
                    candidates
                        .slice(0, 4)
                        .map((m) =>
                            modelShape(m, url.searchParams.get("model")),
                        ),
                );
                for (const format of formats)
                    console.error("Model format (unverified)", format);
            }
        }
    }
    return res;
}

if (
    process.argv[1] &&
    import.meta.url === pathToFileURL(process.argv[1]).href
) {
    const stop = watchVerification(console.error);
    try {
        const result = await inspectDeployment(process.argv[2], (opts) =>
            attest({ ...opts, fetch: reportFetch }),
        );
        process.stdout.write(JSON.stringify(result));
    } catch (err) {
        process.exitCode = discoveryFailure(err);
    } finally {
        stop();
    }
}
