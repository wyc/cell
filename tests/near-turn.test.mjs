// Execute the worker as a process with synthetic hardware, HTTPS peers and
// decoded frames. Keep the real request encryption, framing and receipt checks.
import test from "node:test";
import assert from "node:assert/strict";
import { mkdtemp, copyFile, writeFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { spawnSync } from "node:child_process";
import { generateKeyPairSync, X509Certificate } from "node:crypto";
import { rootCertificates } from "node:tls";
import { peerPin } from "../model/locked.mjs";

const model = "moonshotai/kimi-k3.1-pro-abliterated";
const { privateKey, publicKey } = generateKeyPairSync("ed25519");
const signer = publicKey
    .export({ type: "spki", format: "der" })
    .subarray(-32)
    .toString("hex");
const pin = peerPin(new X509Certificate(rootCertificates[0]).publicKey);

async function fixture(t) {
    const dir = await mkdtemp(join(tmpdir(), "cell-turn-"));
    t.after(() => rm(dir, { recursive: true, force: true }));
    await copyFile(
        new URL("../model/locked.mjs", import.meta.url),
        join(dir, "locked.mjs"),
    );
    await writeFile(
        join(dir, "wire.mjs"),
        `
        export * from "${new URL("../model/wire.mjs", import.meta.url).href}";
        export function responseDecoder() {
            return (blob,kind,seq) => {
                if (process.env.CASE==="decrypt") throw Error("PRIVATE_TEST_PROMPT");
                if (kind===4) return {chunk_count:seq,error:{type:"interrupted"}};
                if (kind===3) return {chunk_count:seq};
                if (blob==="00") return {choices:[]};
                return {id:"sample-1",choices:[{text:"verified"}]};
            };
        }
    `,
    );
    await writeFile(
        join(dir, "peer.mjs"),
        `
        import https from "node:https";
        import tls from "node:tls";
        import { syncBuiltinESMExports } from "node:module";
        import { EventEmitter } from "node:events";
        import { Readable } from "node:stream";
        import { createHash, sign, X509Certificate } from "node:crypto";
        const mode = process.env.CASE;
        const hash = raw => createHash("sha256").update(raw).digest("hex");
        const key = ${JSON.stringify(privateKey.export({ type: "pkcs8", format: "pem" }))};
        let receipt, gets=0, agent;
        tls.checkServerIdentity = () => mode==="bad-host" ? Error("hostname") : undefined;
        https.request = (url, options, callback) => {
            const req = new EventEmitter();
            req.end = body => {
                const post = options.method==="POST";
                if (post) agent=options.agent;
                if (agent!==options.agent || !agent.keepAlive || agent.maxCachedSessions!==0)
                    throw Error("wrong agent");
                const change = mode===(post ? "tls-post":"tls-receipt");
                const error = options.checkServerIdentity(new URL(url).hostname,
                    new X509Certificate(tls.rootCertificates[change ? 1 : 0]));
                if (error) return req.emit("error",error);
                console.error("sent",options.method);
                let data, statusCode=200;
                if (post) {
                    if (mode==="reset") return req.emit("error",Object.assign(Error(),{code:"ECONNRESET"}));
                    if (mode==="conflict") statusCode=409;
                    if (mode.startsWith("http-")) statusCode=Number(mode.slice(5));
                    if (mode==="drop" || mode==="early-close") {
                        const chunks=async function* () {
                            yield Buffer.from("partial PRIVATE_TEST_PROMPT");
                            throw Object.assign(Error("private"), {code:mode==="drop" ? "ECONNRESET" : "ERR_STREAM_PREMATURE_CLOSE"});
                        };
                        return callback(Object.assign(Readable.from(chunks()),{statusCode}));
                    }
                    if (body.includes("PRIVATE_TEST_PROMPT")) throw Error("plaintext");
                    data = JSON.parse(body).stream
                        ? ["data: {\\"encrypted_event\\":\\"01\\"}", "data: {\\"encrypted_end\\":\\"02\\"}", "data: [DONE]", ""].join("\\n\\n")
                        : JSON.stringify({encrypted_response:"03"});
                    if (mode==="abort") data='data: {"encrypted_abort":"private"}\\n\\n';
                    if (mode==="truncated") data=data.split("data: [DONE]")[0];
                    if (mode==="malformed") data='data: {not-json}\\n\\n';
                    if (mode==="metadata")
                        data=': ping\\revent: message\\rdata: {\\rdata: "encrypted_event":"00"}\\r\\r'+data;
                    const text = ${JSON.stringify(model)}+":"+hash(body)+":"+hash(data);
                    receipt = {text,signature_kind:"provider_tee",signing_algo:"ed25519",
                        signing_address:${JSON.stringify(signer)},signature:sign(null,Buffer.from(text),key).toString("hex")};
                    if (mode==="format") receipt={message:"PRIVATE_TEST_PROMPT"};
                    if (mode==="signer") receipt.signing_address="aa".repeat(32);
                    if (mode==="coverage") receipt.text+=" ";
                    if (mode==="bad-signature") receipt.signature="0".repeat(128);
                } else {
                    if (mode==="late" && !gets++) statusCode=404;
                    data=JSON.stringify(receipt);
                    if (mode==="bad-json") data="PRIVATE_TEST_PROMPT";
                }
                callback(Object.assign(Readable.from([Buffer.from(data)]),{statusCode}));
            };
            return req;
        };
        syncBuiltinESMExports();
    `,
    );
    return (mode, stream) =>
        spawnSync(process.execPath, ["--import", "./peer.mjs", "locked.mjs"], {
            cwd: dir,
            encoding: "utf8",
            timeout: 5000,
            env: { CASE: mode },
            input: JSON.stringify({
                markers: [],
                key: "test-only",
                request: {
                    model,
                    messages: [
                        { role: "user", content: "PRIVATE_TEST_PROMPT" },
                    ],
                    stream,
                },
                policy: {
                    model,
                    ttl: 60000,
                    rotation: "near-hardware-v1",
                    compose: [],
                    gateway: [],
                },
                cached: {
                    model,
                    at: Date.now(),
                    signer,
                    algo: "ed25519",
                    gpu: { verified: true, devices: 1 },
                    tcb: "UpToDate",
                    composeHash: "1".repeat(64),
                    launchHash: "2".repeat(64),
                    gateway: {
                        tcb: "UpToDate",
                        tlsFingerprint: pin,
                        composeHash: "3".repeat(64),
                        launchHash: "4".repeat(64),
                    },
                },
            }),
        });
}

test("late receipt recovers the existing encrypted completion for JSON and SSE", async (t) => {
    const run = await fixture(t);
    for (const stream of [true, false]) {
        const result = run("late", stream);
        assert.equal(result.status, 0, result.stderr);
        assert.equal(JSON.parse(result.stdout).id, "sample-1");
        assert.equal(result.stderr, "sent POST\nsent GET\nsent GET\n");
    }
});

test("a signed metadata-first SSE stream uses the original bytes and a single POST", async (t) => {
    const run = await fixture(t);
    const r = run("metadata", true);
    assert.equal(r.status, 0, r.stderr);
    assert.equal(JSON.parse(r.stdout).id, "sample-1");
    assert.equal(r.stderr, "sent POST\nsent GET\n");
});

test("only a pre-send TLS pin change qualifies for transparent re-attestation", async (t) => {
    const run = await fixture(t);
    for (const [mode, code, posts] of [
        ["tls-post", 92, 0],
        ["bad-host", 31, 0],
        ["tls-receipt", 93, 1],
        ["conflict", 93, 1],
        ["reset", 36, 1],
        ["http-400", 96, 1],
        ["http-413", 99, 1],
        ["http-503", 97, 1],
        ["http-504", 33, 1],
        ["drop", 109, 1],
        ["early-close", 110, 1],
        ["abort", 108, 1],
        ["truncated", 101, 1],
        ["malformed", 102, 1],
        ["decrypt", 103, 1],
        ["format", 104, 1],
        ["bad-json", 104, 1],
        ["signer", 105, 1],
        ["coverage", 106, 1],
        ["bad-signature", 107, 1],
    ]) {
        const r = run(mode, true);
        assert.equal(r.stdout, "");
        assert.equal(r.status, code, mode + ": " + r.stderr);
        assert.equal(r.stderr.match(/sent POST/g)?.length ?? 0, posts);
        if (code >= 101)
            assert.equal(
                r.stderr,
                code >= 104 && code <= 107 ? "sent POST\nsent GET\n" : "sent POST\n",
            );
        assert.doesNotMatch(r.stderr, /test-only|PRIVATE_TEST_PROMPT/);
    }
});

test("Cell and NEAR SDK agree on provider signatures over exact JSON and streamed bytes", async () => {
    const { verifyReceipt, rotationModels } = await import("../model/wire.mjs");
    const { createRequire } = await import("node:module");
    const require = createRequire(
        new URL("../model/package.json", import.meta.url),
    );
    const { verifyModelResponse } = await import(
        require.resolve("@nearai/inference-sdk")
    );
    const { createHash, sign } = await import("node:crypto");
    const hash = (bytes) => createHash("sha256").update(bytes).digest("hex");
    for (const id of rotationModels) {
        for (const stream of [true, false]) {
            const req = Buffer.from(
                JSON.stringify({ model: id, stream, encrypted_request: "ab" }),
            );
            const res = Buffer.from(
                stream
                    ? 'data: {"encrypted_event":"cd"}\n\ndata: [DONE]\n\n'
                    : '{"encrypted_response":"cd"}',
            );
            const signedText = id + ":" + hash(req) + ":" + hash(res);
            const valid = sign(
                null,
                Buffer.from(signedText),
                privateKey,
            ).toString("hex");
            for (const [
                requestBody,
                responseBody,
                signature,
                address,
                kind,
                ok,
            ] of [
                [req, res, valid, signer, "provider_tee", true],
                [req, res, valid, signer, "gateway", false],
                [req, res, valid, "ab".repeat(32), "provider_tee", false],
                [req, res, "0".repeat(128), signer, "provider_tee", false],
                [
                    req,
                    Buffer.concat([res, Buffer.from(" ")]),
                    valid,
                    signer,
                    "provider_tee",
                    false,
                ],
                [
                    Buffer.concat([req, Buffer.from(" ")]),
                    res,
                    valid,
                    signer,
                    "provider_tee",
                    false,
                ],
            ]) {
                const identity = {
                    signingAlgo: "ed25519",
                    signingAddress: signer,
                };
                const sdk = () =>
                    verifyModelResponse({
                        requestBody,
                        responseBody,
                        signature: {
                            signer: identity,
                            kind,
                            signedText,
                            signature,
                        },
                        attestation: {
                            signer: { ...identity, signingAddress: address },
                        },
                    });
                const cell = () =>
                    verifyReceipt({
                        model: id,
                        signer: address,
                        requestBytes: requestBody,
                        responseBytes: responseBody,
                        require: "provider_tee",
                        receipt: {
                            signature,
                            signature_kind: kind,
                            signing_algo: "ed25519",
                            signing_address: signer,
                            text: signedText,
                        },
                    });
                for (const verify of [sdk, cell]) {
                    if (ok) assert.doesNotThrow(verify);
                    else assert.throws(verify);
                }
            }
        }
    }
});
