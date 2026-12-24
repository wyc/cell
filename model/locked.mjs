// One request per process. No unauthenticated HTTP listener, no plaintext fallback.
import { randomBytes, createHash, X509Certificate } from "node:crypto";
import { writeSync } from "node:fs";
import { checkServerIdentity } from "node:tls";
import { Agent, request as httpsRequest } from "node:https";
import { pathToFileURL } from "node:url";
import { setTimeout as sleep } from "node:timers/promises";
import {
    EvidenceError,
    DstackError,
    attest,
    fetchReceipt,
    verifyReceipt,
    encryptRequest,
    responseDecoder,
    ReceiptError,
    ed25519,
    ENDPOINT,
    DEFAULT_API,
    providerEndpoint,
    publicLookup,
    networkDenied,
    setupEvidenceTransport,
    rotationModels,
} from "./wire.mjs";

export function peerPin(key) {
    return createHash("sha256")
        .update(key.export({ type: "spki", format: "der" }))
        .digest("hex");
}

class PeerChanged extends Error {}

// Only this turn's receipt GET may reuse the POST connection. Every new
// socket must validate the hostname and the same attested SPKI.
export function pinnedFetch(pin, agent) {
    return (url, init) =>
        new Promise((resolve, reject) => {
            providerEndpoint(url, init.method || "GET");
            const req = httpsRequest(
                url,
                {
                    agent,
                    lookup: publicLookup,
                    method: init.method || "GET",
                    signal: init.signal,
                    headers: init.headers,
                    checkServerIdentity(host, cert) {
                        const error = checkServerIdentity(host, cert);
                        if (error) return error;
                        if (
                            peerPin(new X509Certificate(cert.raw).publicKey) !==
                            pin
                        )
                            return new PeerChanged("gateway changed");
                    },
                },
                (res) => {
                    if (res.statusCode !== 200) {
                        res.destroy();
                        reject(
                            Object.assign(Error("upstream denied"), {
                                statusCode: res.statusCode,
                            }),
                        );
                        return;
                    }
                    resolve({
                        ok: true,
                        body: res,
                        async json() {
                            const parts = [];
                            let bytes = 0;
                            for await (const part of res) {
                                bytes += part.length;
                                if (bytes > 65536)
                                    throw Error("oversized receipt");
                                parts.push(part);
                            }
                            try {
                                return JSON.parse(
                                    new TextDecoder("utf-8", {
                                        fatal: true,
                                    }).decode(Buffer.concat(parts)),
                                );
                            } catch {
                                throw new ReceiptError("format");
                            }
                        },
                    });
                },
            );
            const handshake = setTimeout(
                () => req.destroy(Error("TLS timeout")),
                15000,
            );
            handshake.unref();
            req.once("socket", (socket) =>
                req.reusedSocket
                    ? clearTimeout(handshake)
                    : socket.once("secureConnect", () =>
                          clearTimeout(handshake),
                      ),
            );
            req.once("close", () => clearTimeout(handshake));
            req.on("error", reject);
            req.end(init.body);
        });
}

export function screen(json, markers) {
    const text = JSON.stringify(json);
    if (markers.some((m) => m && text.includes(m))) throw Error("canary");
    if (
        /-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----|\b(?:gh[pousr]_[A-Za-z0-9]{30,}|AKIA[A-Z0-9]{16}|sk-[a-zA-Z0-9_-]{24,})/.test(
            text,
        )
    )
        throw Error("credential");
}
function checkHardware(ev, model, ttl) {
    const age = Date.now() - ev.at;
    if (
        !Number.isFinite(age) ||
        age < 0 ||
        age >= ttl ||
        ev.model !== model ||
        !/^[0-9a-f]{64}$/i.test(ev.signer) ||
        ev.tcb !== "UpToDate" ||
        ev.gateway?.tcb !== "UpToDate" ||
        ev.gpu?.verified !== true ||
        !(ev.gpu.devices > 0)
    )
        throw Error("unapproved evidence");
}

// Discovery never receives a credential, workspace or prompt. These are
// candidates for operator review, never a substitute for checkEvidence.
export async function inspectDeployment(model, verify = attest) {
    const ev = await verify({ model, dcap: true, tcbStatuses: ["UpToDate"] });
    checkHardware(ev, model, 60000);
    const compose = ev.composeHash;
    const gateway = ev.gateway.composeHash;
    if (
        ev.algo !== "ed25519" ||
        ![compose, gateway].every(
            (v) => typeof v === "string" && /^[0-9a-f]{64}$/.test(v),
        )
    )
        throw Error("invalid deployment evidence");
    const modelLaunch = ev.launchHash;
    const gatewayLaunch = ev.gateway.launchHash;
    if (
        ![modelLaunch, gatewayLaunch].every(
            (v) => typeof v === "string" && /^[0-9a-f]{64}$/.test(v),
        )
    )
        throw Error("invalid launch evidence");
    const result = { model, compose, gateway, modelLaunch, gatewayLaunch };
    if (ev.platform) result.platform = ev.platform;
    if (ev.quoteVersion && ev.gateway.quoteVersion)
        result.versions = [ev.quoteVersion, ev.gateway.quoteVersion];
    return result;
}

// Only return fixed status codes to the host. Evidence errors can include
// remote text and should never be printed to the operator's terminal.
export function discoveryFailure(err) {
    if (err instanceof EvidenceError || err instanceof DstackError)
        return err.discoveryCode;
    const reason = err?.message ?? "";
    if (
        reason === "fetch failed" ||
        err?.name === "TimeoutError" ||
        reason === "TLS timeout"
    )
        return 20;
    if (/^no model evidence|^model mismatch|^attestation 404$/.test(reason))
        return 21;
    if (/GPU|NRAS/.test(reason)) return 22;
    if (reason === "gateway TLS fingerprint mismatch") return 25;
    if (reason === "no gateway evidence") return 26;
    if (reason === "no model Intel quote") return 29;
    if (/^gateway|quote|TCB|MRCONFIGID|RTMR/.test(reason)) return 23;
    if (reason === "attestation 429") return 27;
    if (/^attestation 5\d\d$/.test(reason)) return 28;
    if (/^attestation 4\d\d$/.test(reason)) return 24;
    return 1;
}

class DeploymentMismatch extends Error {}

export function checkEvidence(ev, policy) {
    checkHardware(ev, policy.model, policy.ttl);
    if (policy.rotation !== undefined) {
        const measurements = [
            ev.composeHash,
            ev.launchHash,
            ev.gateway.composeHash,
            ev.gateway.launchHash,
            ev.gateway.tlsFingerprint,
        ];
        if (
            policy.rotation !== "near-hardware-v1" ||
            !rotationModels.includes(policy.model) ||
            ev.algo !== "ed25519" ||
            measurements.some(
                (value) =>
                    typeof value !== "string" ||
                    !/^[a-f0-9]{64}$/.test(value) ||
                    /^0+$/.test(value),
            )
        )
            throw Error("invalid automatic deployment");
        return;
    }
    if (
        (ev.platform && !policy.deployments?.length) ||
        !policy.compose.includes(ev.composeHash) ||
        !policy.gateway.includes(ev.gateway.composeHash) ||
        (policy.deployments !== undefined &&
            !policy.deployments.some(
                (row) =>
                    row.compose === ev.composeHash &&
                    row.gateway === ev.gateway.composeHash &&
                    row.modelLaunch === ev.launchHash &&
                    row.gatewayLaunch === ev.gateway.launchHash,
            ))
    )
        throw new DeploymentMismatch("unapproved evidence");
}
// Replicas with the same compose hash can have different launch measurements.
// Apply the complete policy during selection, then check the final result
// (including cached evidence) again before using the key.
export async function attestApproved(policy, verify = attest, wait = sleep) {
    // Each sample gets a new nonce. Only retry discovery, never a completion.
    for (let attempt = 0; ; attempt++) {
        let mismatch;
        try {
            return await verify({
                model: policy.model,
                dcap: true,
                tcbStatuses: ["UpToDate"],
                checkCandidate(ev) {
                    try {
                        checkEvidence(ev, policy);
                    } catch (err) {
                        if (err instanceof DeploymentMismatch) mismatch = err;
                        throw err;
                    }
                },
            });
        } catch (err) {
            if (err instanceof DstackError && err.throttled) throw err;
            // A later unhealthy replica must not hide a verified mismatch.
            const reason = discoveryFailure(err);
            if (attempt || (!mismatch && ![20, 25, 28].includes(reason)))
                throw mismatch ?? err;
            if (!mismatch && reason !== 25) await wait(500);
        }
    }
}
export async function renew(policy, verify = attest) {
    const ev = await attestApproved(policy, verify);
    checkEvidence(ev, policy);
    return ev;
}
export function terminal(end, n) {
    if (!end || end.chunk_count !== n || Object.keys(end).length !== 1)
        throw Error("incomplete stream");
}
class IncompleteStream extends Error {}
class ResponseDecodeError extends Error {}
class ProviderAbort extends Error {}

function recordData(block) {
    // The common case avoids creating an array of lines for every token.
    if (block.startsWith("data:") && !block.includes("\n"))
        return block.slice(5).trim();
    const data = [];
    for (const line of block.split("\n")) {
        if (!line || line.startsWith(":")) continue;
        if (line.startsWith("data:"))
            data.push(line.slice(5).replace(/^ /, ""));
        else if (line === "data") data.push("");
        else if (line.startsWith("event:")) {
            if (line.slice(6).trim() === "error") throw Error("stream error");
        } else if (!/^(id|retry):/.test(line)) throw Error("invalid stream");
    }
    return data.length ? data.join("\n").trim() : null;
}

function envelope(o, stream) {
    if (!o || typeof o !== "object" || Array.isArray(o))
        throw Error("invalid envelope");
    const fields = stream
        ? ["encrypted_event", "encrypted_end", "encrypted_abort"]
        : ["encrypted_response"];
    let field;
    for (const key of Object.keys(o)) {
        if (fields.includes(key)) {
            if (field || typeof o[key] !== "string" || !o[key])
                throw Error("invalid ciphertext");
            field = key;
        } else if (
            ![
                "id",
                "object",
                "created",
                "model",
                "service_tier",
                "usage",
            ].includes(key)
        )
            throw Error("unknown envelope field");
    }
    if (!field) throw Error("missing ciphertext");
    return field;
}

function checkId(id, observed) {
    if (observed == null) return id;
    if (typeof observed !== "string" || !observed || (id && id !== observed))
        throw Error("inconsistent completion id");
    return observed;
}

export function events(wire, open) {
    let ended = false,
        done = false,
        id;
    const output = [];
    // Parse a view only. Receipt verification always hashes the original bytes.
    const text = new TextDecoder("utf-8", { fatal: true })
        .decode(wire)
        .replace(/\r\n?/g, "\n");
    for (const block of text.split("\n\n")) {
        if (!block) continue;
        const data = recordData(block);
        if (data === null) continue;
        if (done) throw Error("unexpected frame");
        if (data === "[DONE]") {
            if (!ended) throw new IncompleteStream();
            done = true;
            continue;
        }
        if (ended) throw Error("unexpected frame");
        const o = JSON.parse(data);
        const field = envelope(o, true);
        const seq = output.length;
        if (field === "encrypted_event") {
            const inner = open(o[field], 2, seq, false);
            if (
                !inner ||
                typeof inner !== "object" ||
                Array.isArray(inner) ||
                inner.error ||
                (o.id != null && o.id !== inner.id)
            )
                throw Error("invalid event");
            // Initial metadata can precede the ID. Only a decrypted ID can
            // select the receipt, and all subsequent IDs must agree.
            id = checkId(id, inner.id);
            output.push(inner);
        } else {
            checkId(id, o.id);
            if (field === "encrypted_abort") {
                const abort = open(o[field], 4, seq, true);
                if (
                    abort?.chunk_count !== seq ||
                    !abort.error ||
                    typeof abort.error !== "object"
                )
                    throw Error("invalid abort");
                throw new ProviderAbort();
            }
            terminal(open(o[field], 3, seq, true), seq);
            ended = true;
        }
    }
    if (!done || !ended) throw new IncompleteStream();
    if (!id) throw Error("missing completion id");
    return { id, output };
}

function single(wire, open) {
    const outer = JSON.parse(
        new TextDecoder("utf-8", { fatal: true }).decode(wire),
    );
    const output = open(outer[envelope(outer, false)], 1, 0, true);
    if (!output || output.error || (outer.id != null && outer.id !== output.id))
        throw Error("invalid response");
    return { id: checkId(undefined, output.id), output };
}

// One process serves one turn. Only fixed exit codes cross the boundary.
export function turnFailure(err, stage) {
    // Only discovery runs in this stage. No inference request has been sent.
    if (stage === "attestation" && [20, 28].includes(discoveryFailure(err)))
        return 111;
    if (err instanceof IncompleteStream) return 101;
    if (err instanceof ResponseDecodeError) return 103;
    if (err instanceof ProviderAbort) return 108;
    if (err instanceof ReceiptError)
        return (
            { format: 104, signer: 105, coverage: 106, signature: 107 }[
                err.reason
            ] ?? 32
        );
    if (stage === "decoding") return 102;
    if (err?.statusCode >= 300 && err?.statusCode < 400) return 95;
    // Only the TLS callback on the initial POST can prove nothing was sent.
    if (err instanceof PeerChanged) return stage === "provider" ? 92 : 93;
    if (stage === "provider" && err?.statusCode === 409) return 93;
    if (stage === "receipt" && ![401, 403, 429].includes(err?.statusCode))
        return 94;
    if (
        ["AbortError", "TimeoutError"].includes(err?.name) ||
        ["ETIMEDOUT", "ABORT_ERR"].includes(err?.code) ||
        err?.message === "TLS timeout"
    )
        return 33;
    if (err?.statusCode === 429) return 34;
    if ([401, 403].includes(err?.statusCode)) return 35;
    if (stage === "provider") {
        const status = err?.statusCode;
        if (status === 408 || status === 504) return 33;
        if (status === 413) return 99;
        if (status >= 400 && status < 500) return 96;
        if (status >= 500 && status < 600) return 97;
    }
    if (stage === "response" && err?.message === "response too large")
        return 100;
    if (stage === "response") {
        const code = err?.code ?? err?.cause?.code;
        if (code === "ECONNRESET") return 109;
        if (code === "ERR_STREAM_PREMATURE_CLOSE") return 110;
    }
    if (err?.statusCode >= 400) return 31;
    if (
        [
            "ECONNRESET",
            "ECONNREFUSED",
            "ENOTFOUND",
            "EAI_AGAIN",
            "EHOSTUNREACH",
        ].includes(err?.code ?? err?.cause?.code)
    )
        return 36;
    if (
        err?.message === "gateway changed" ||
        String(err?.code).startsWith("ERR_TLS")
    )
        return 32;
    if (stage === "policy") return 30;
    if (stage === "attestation") {
        if (err?.message === "attestation 429") return 34;
        if (err instanceof DeploymentMismatch) return 91;
        if (err instanceof DstackError && err.throttled)
            return err.discoveryCode;
        if (err instanceof EvidenceError) {
            if ([40, 58, 59, 60, 78, 79].includes(err.discoveryCode)) return 38;
            if ([47, 67].includes(err.discoveryCode)) return 39;
        }
        if (err instanceof DstackError && err.discoveryCode === 81) return 39;
        return 37;
    }
    return stage === "provider" ? 31 : 32;
}
// Keep the original completion ID, authorization and attested TLS pin.
// Verification is outside this loop. Never retry invalid signed data.
export async function lookupReceipt(options, wait = sleep) {
    const deadline = performance.now() + 15000;
    for (let attempt = 0; ; attempt++) {
        const timeoutMs = Math.ceil(deadline - performance.now());
        if (timeoutMs <= 0) throw Error("receipt deadline");
        try {
            return await fetchReceipt({ ...options, timeoutMs });
        } catch (err) {
            const transient =
                [404, 502, 503, 504].includes(err?.statusCode) ||
                [
                    "ECONNRESET",
                    "EAI_AGAIN",
                    "ECONNREFUSED",
                    "ERR_STREAM_PREMATURE_CLOSE",
                ].includes(err?.code);
            if (!transient || attempt >= 2) throw err;
            await wait(attempt === 0 ? 250 : 750);
        }
    }
}
let stage = "policy";
function progress(code) {
    if (process.argv[2] === "--progress-fd")
        writeSync(Number(process.argv[3]), code);
}
async function turn({ request, policy, markers, key, cached }, agent) {
    screen(request, markers);
    const model = policy.model;
    if (
        request.model !== model ||
        request.encrypted_request ||
        !Array.isArray(request.messages)
    )
        throw Error("invalid request");
    const stream = request.stream === true;
    const limit = request.max_completion_tokens ?? request.max_tokens ?? 16384;
    if (
        !Number.isSafeInteger(limit) ||
        limit < 1 ||
        (request.n != null && request.n !== 1)
    )
        throw Error("bad limit");
    const field =
        request.max_completion_tokens != null
            ? "max_completion_tokens"
            : "max_tokens";
    delete request.max_tokens;
    request[field] = Math.min(limit, 16384);
    stage = "attestation";
    progress("A");
    const ev = cached ?? (await attestApproved(policy));
    checkEvidence(ev, policy);
    stage = "verification";
    const reply = Buffer.from(ed25519.getPublicKey(randomBytes(32))).toString(
        "hex",
    );
    const e = encryptRequest(request, model, ev.signer, reply, stream);
    const body = JSON.stringify({ model, stream, encrypted_request: e.hex });
    const authorization = "Bearer " + key;
    const gateway = pinnedFetch(ev.gateway.tlsFingerprint, agent);
    stage = "provider";
    progress("G");
    const response = await gateway(DEFAULT_API + ENDPOINT, {
        method: "POST",
        body,
        redirect: "error",
        signal: AbortSignal.timeout(540000),
        headers: {
            authorization,
            accept: stream ? "text/event-stream" : "application/json",
            "content-type": "application/json",
            "accept-encoding": "identity",
            "x-no-aliasing": "true",
            "x-signing-algo": "ed25519",
            "x-client-pub-key": reply,
            "x-model-pub-key": ev.signer,
            "x-encryption-version": "4",
        },
    });
    stage = "response";
    let size = 0;
    const parts = [];
    for await (const chunk of response.body) {
        size += chunk.length;
        if (size > 32 * 1024 * 1024) throw Error("response too large");
        parts.push(chunk);
    }
    stage = "decoding";
    const wire = parts.length === 1 ? parts[0] : Buffer.concat(parts, size);
    const decode = responseDecoder(e.shared, reply, e.nonce, stream);
    const open = (...args) => {
        try {
            return decode(...args);
        } catch {
            throw new ResponseDecodeError();
        }
    };
    const { id, output } = stream ? events(wire, open) : single(wire, open);
    if (!id || typeof id !== "string") throw Error("missing completion id");
    stage = "receipt";
    progress("R");
    const receipt = await lookupReceipt({
        api: DEFAULT_API,
        completionId: id,
        authorization,
        algo: "ed25519",
        fetch: gateway,
    });
    stage = "verification";
    progress("V");
    verifyReceipt({
        model,
        signer: ev.signer,
        requestBytes: Buffer.from(body),
        responseBytes: wire,
        require: "provider_tee",
        receipt,
    });
    return { request, id, output, receipt, evidence: ev, stream };
}
if (
    process.argv[1] &&
    import.meta.url === pathToFileURL(process.argv[1]).href
) {
    const inspecting =
        process.argv[2] === "--inspect-deployment" && process.argv.length === 4;
    try {
        if (inspecting) {
            setupEvidenceTransport(process.argv[3]);
            process.stdout.write(
                JSON.stringify(await inspectDeployment(process.argv[3])),
            );
        } else {
            let raw = "";
            process.stdin.setEncoding("utf8");
            for await (const chunk of process.stdin) raw += chunk;
            const payload = JSON.parse(raw);
            const renewal =
                process.argv.length === 3 && process.argv[2] === "--renew";
            setupEvidenceTransport(
                renewal ? payload.model : payload.policy.model,
            );
            if (renewal) {
                stage = "attestation";
                process.stdout.write(JSON.stringify(await renew(payload)));
            } else {
                // No TLS session resumption, cross-turn pool or shared credentials.
                const agent = new Agent({
                    keepAlive: true,
                    maxSockets: 1,
                    maxFreeSockets: 1,
                    maxCachedSessions: 0,
                });
                try {
                    process.stdout.write(
                        JSON.stringify(await turn(payload, agent)),
                    );
                } finally {
                    agent.destroy();
                }
            }
        }
    } catch (err) {
        process.exitCode = networkDenied()
            ? 95
            : inspecting
              ? discoveryFailure(err)
              : turnFailure(err, stage);
    }
}
