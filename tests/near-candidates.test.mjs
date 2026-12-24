// Synthetic NEAR report, fresh keys, no network. Only the copy in a private
// temporary folder uses a test DCAP module. The release bundle is untouched.
import test from "node:test";
import assert from "node:assert/strict";
import { createHash, generateKeyPairSync, sign } from "node:crypto";
import { copyFile, mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const model = "deepseek-ai/DeepSeek-V4.1-Flash-1214-abliterated";
const nonce = Buffer.alloc(32, 1);
const sha = (bytes) => createHash("sha256").update(bytes).digest();
const { publicKey, privateKey } = generateKeyPairSync("ec", {
    namedCurve: "P-384",
});
const encode = (value) =>
    Buffer.from(JSON.stringify(value)).toString("base64url");
const jwt =
    encode({ alg: "ES384", kid: "test" }) +
    "." +
    encode({
        eat_nonce: nonce.toString("hex"),
        "x-nvidia-overall-att-result": true,
        exp: Math.floor(Date.now() / 1000) + 60,
    });
const signature = sign("sha384", Buffer.from(jwt), {
    key: privateKey,
    dsaEncoding: "ieee-p1363",
}).toString("base64url");

function candidate(tag, type = 0) {
    const length = [584, 384, 584, 648, 885][type];
    const start = type ? 54 : 48;
    const end = start + length;
    // Syntactically valid TDX envelope with dummy authentication data.
    const q = Buffer.alloc(end + 4 + 590);
    q.writeUInt16LE(type ? 5 : 4);
    q.writeUInt16LE(2, 2);
    q.writeUInt32LE(0x81, 4);
    if (type) {
        q.writeUInt16LE(type, 48);
        q.writeUInt32LE(length, 50);
    }
    q.writeUInt32LE(590, end);
    q.writeUInt16LE(6, end + 4 + 128);
    q.writeUInt32LE(456, end + 4 + 130);
    q.writeUInt16LE(5, end + 4 + 588 - 4);
    const body = q.subarray(start, end);
    body[0] = tag;
    body[184] = 1;
    sha("test").copy(body, 185);
    const signer = Buffer.alloc(32, tag);
    const tls = Buffer.alloc(32, 5);
    sha(Buffer.concat([signer, tls])).copy(body, 520);
    nonce.copy(body, 552);
    return {
        model_name: model,
        signing_algo: "ed25519",
        signing_address: signer.toString("hex"),
        tls_cert_fingerprint: tls.toString("hex"),
        intel_quote: q.toString("hex"),
        info: { tcb_info: { app_compose: "test", event_log: [] } },
        nvidia_payload: JSON.stringify({
            nonce: nonce.toString("hex"),
            evidence_list: [{ arch: "test" }],
        }),
    };
}

async function fixture(t) {
    const dir = await mkdtemp(join(tmpdir(), "cell-test-"));
    t.after(() => rm(dir, { recursive: true, force: true }));
    for (const name of ["locked.mjs", "wire.mjs"])
        await copyFile(
            new URL("../model/" + name, import.meta.url),
            join(dir, name),
        );
    await writeFile(join(dir, "package.json"), '{"type":"module"}');
    await writeFile(
        join(dir, "dcap.bundle.js"),
        `
        export { Quote } from "${new URL("../model/dcap.bundle.js", import.meta.url).href}";
        export const getCollateralAndVerify = async quote => {
            const tag = quote[quote[0] === 5 ? 54 : 48];
            if (tag === 3) throw Error("do not display untrusted text");
            return {status: tag === 2 ? "OutOfDate" : "UpToDate"};
        };
    `,
    );
    await writeFile(
        join(dir, "near.bundle.mjs"),
        `
        import assert from "node:assert/strict";
        import { channel } from "node:diagnostics_channel";
        export const supportedNode = true;
        export const createTdxQuoteVerifier = () => async () => ({});
        export const modelAttestationFromDstack = a => ({ ...a, intelQuote: "", eventLog: [] });
        export async function verifyDirectModelAttestation({attestation: a, policy, clientBinding, verifiers}) {
            assert.deepEqual(policy, {acceptedTcbStatuses:["UpToDate"], gpuEvidence:"required"});
            assert.equal(a.nonce, clientBinding.nonce);
            assert.equal(a.spkiFingerprint, "05".repeat(32));
            assert.equal(a.signer.signingAlgo, "ed25519");
            assert.equal(a.signer.signingAddress, a.signingPublicKey);
            assert.equal(a.intelQuote, "");
            assert.ok(a.nvidiaPayload);
            const runtimeMeasurements = {composeHash: "${sha("test").toString("hex")}"};
            const ev = {signer:a.signer, signingPublicKey:a.signingPublicKey, tcbStatus:"UpToDate", gpuEvidence:"verified",
                        spkiFingerprint:a.spkiFingerprint, deployment:{appCompose:a.appCompose, runtimeMeasurements}};
            const tag = a.dstackAttestation;
            if (["07", "08", "09"].includes(tag)) {
                channel("undici:request:headers").publish({
                    request: { origin: "https://kdsintf.amd.com" },
                    response: {statusCode: 429, headers: [Buffer.from("Retry-After"), Buffer.from(tag === "08" ? "180" : "bad")]},
                });
                if (tag !== "09") {
                    const error = new Error("private", {cause: new Error("429")});
                    error.failure = {code:"quote.collateral_unavailable"};
                    throw error;
                }
            }
            if (tag === "deadbeef") throw Error("secret report");
            if (tag.length > 1000) await verifiers.tdxQuote(tag);
            else runtimeMeasurements.snpLaunchMeasurement = (tag === "00" ? "00" : "11").repeat(48);
            if (tag === "02") ev.tcbStatus = "OutOfDate";
            if (tag === "03") ev.gpuEvidence = "not_provided";
            if (tag === "04") ev.signingPublicKey = "00".repeat(32);
            if (tag === "05") runtimeMeasurements.composeHash = "ff".repeat(32);
            if (tag === "06") delete runtimeMeasurements.snpLaunchMeasurement;
            return ev;
        }`,
    );
    const { attest } = await import(pathToFileURL(join(dir, "wire.mjs")));
    const { discoveryFailure, attestApproved, turnFailure, renew } =
        await import(pathToFileURL(join(dir, "locked.mjs")));
    const check = (models, gateway = candidate(1), options = {}) =>
        attest({
            ...options,
            model,
            nonce,
            dcap: true,
            tcbStatuses: ["UpToDate"],
            checkTls: false,
            fetch: async (url) => {
                if (
                    url instanceof URL &&
                    url.pathname === "/v1/attestation/report"
                )
                    return Response.json({
                        gateway_attestation: gateway,
                        model_attestations: models,
                    });
                if (url.endsWith("/gpu"))
                    return Response.json([["JWT", jwt + "." + signature]]);
                if (url.endsWith("/jwks.json"))
                    return Response.json({
                        keys: [
                            {
                                ...publicKey.export({ format: "jwk" }),
                                kid: "test",
                            },
                        ],
                    });
                throw Error("unexpected URL");
            },
        });
    return { check, discoveryFailure, attestApproved, turnFailure, renew };
}

test("inference selects a verified replica matching one complete deployment", async (t) => {
    const { check, attestApproved, turnFailure, renew } = await fixture(t);
    const good = candidate(4);
    const other = candidate(5);
    const ev = await check([good]);
    const row = {
        compose: ev.composeHash,
        gateway: ev.gateway.composeHash,
        modelLaunch: ev.launchHash,
        gatewayLaunch: ev.gateway.launchHash,
    };
    const policy = {
        model,
        ttl: 60000,
        compose: [row.compose],
        gateway: [row.gateway],
        deployments: [row],
    };
    const select = (models, gateway) =>
        attestApproved(policy, (opts) => check(models, gateway, opts));
    assert.equal((await select([other, good])).signer, good.signing_address);
    await assert.rejects(
        select([other]),
        (e) => turnFailure(e, "attestation") === 91,
    );
    await assert.rejects(
        select([candidate(2)]),
        (e) => turnFailure(e, "attestation") !== 91,
    );
    const next = await check([other], candidate(6));
    policy.deployments.push({
        ...row,
        modelLaunch: next.launchHash,
        gatewayLaunch: next.gateway.launchHash,
    });
    assert.equal(
        (await renew(policy, (opts) => check([other], candidate(6), opts)))
            .signer,
        next.signer,
    );
    await assert.rejects(select([other]));
    await assert.rejects(select([good], candidate(6)));
    await assert.rejects(select([candidate(2), other]));
});

test("1214 only selects a replica after its own platform verification", async (t) => {
    const { check } = await fixture(t);
    for (const rejected of [candidate(2), candidate(3)]) {
        const good = candidate(4);
        const selected = await check([rejected, good]);
        assert.equal(selected.signer, good.signing_address);
        assert.equal(selected.tcb, "UpToDate");
        assert.equal(selected.gateway.tcb, "UpToDate");
        assert.equal(selected.gpu.verified, true);
        assert.equal(selected.gpu.devices, 1);
    }
});

test("diagnostics distinguish gateway, model, and failure stage without accepting bad evidence", async (t) => {
    const { check, discoveryFailure } = await fixture(t);
    const badNonce = candidate(4);
    badNonce.intel_quote = mutate(badNonce, 600).intel_quote;
    for (const [models, gateway, code] of [
        [[candidate(2)], candidate(1), 70],
        [[candidate(4)], candidate(2), 50],
        [[candidate(3)], candidate(1), 68],
        [[candidate(4)], candidate(3), 48],
        [[badNonce], candidate(1), 62],
        [[candidate(4)], badNonce, 42],
    ]) {
        await assert.rejects(check(models, gateway), (err) => {
            assert.equal(discoveryFailure(err), code);
            assert.doesNotMatch(err.message, /untrusted text/);
            return true;
        });
    }
});

function mutate(value, offset) {
    const raw = Buffer.from(value.intel_quote, "hex");
    raw[offset] ^= 1;
    return { ...value, intel_quote: raw.toString("hex") };
}

function paddedV4(tag, declared = 4936) {
    const entry = candidate(tag);
    const raw = Buffer.alloc(declared + 70);
    Buffer.from(entry.intel_quote, "hex").copy(raw);
    const auth = 632 + 4;
    raw.writeUInt32LE(declared - auth, 632);
    raw.writeUInt32LE(declared - auth - 134, auth + 130);
    raw.writeUInt32LE(declared - auth - 590, auth + 586);
    raw.fill(1, auth + 590, declared);
    return { ...entry, intel_quote: raw.toString("hex") };
}

test("NEAR v4 certificate length changes preserve the launch and all checks", async (t) => {
    const { check } = await fixture(t);
    const original = await check([paddedV4(4)], paddedV4(1));
    for (const size of [4940, 4938]) {
        const g = paddedV4(1, size);
        const m = paddedV4(4, size);
        const ev = await check([m], g);
        assert.equal(ev.launchHash, original.launchHash);
        assert.equal(ev.gateway.launchHash, original.gateway.launchHash);
        for (const offset of [size, size + 69, 632, 636 + 130, 636 + 586])
            await assert.rejects(check([m], mutate(g, offset)));
        for (const hex of [g.intel_quote.slice(0, -2), g.intel_quote + "00"])
            await assert.rejects(check([m], { ...g, intel_quote: hex }));
        await assert.rejects(check([m], paddedV4(3, size))); // DCAP fails
        await assert.rejects(check([m], paddedV4(2, size))); // stale TCB
    }
});

test("NEAR v4 padding permits only 70 zero bytes after the declared quote", async (t) => {
    const { check } = await fixture(t);
    const m = paddedV4(4);
    const g = paddedV4(1);
    const ev = await check([m], g);
    const plain = await check([
        { ...m, intel_quote: m.intel_quote.slice(0, 4936 * 2) },
    ]);
    assert.equal(ev.launchHash, plain.launchHash);
    assert.equal(ev.gateway.launchHash, plain.gateway.launchHash);
    for (const i of [4936, 5005]) {
        await assert.rejects(check([mutate(m, i)], g));
        await assert.rejects(check([m], mutate(g, i)));
    }
    for (const size of [4935, 4937, 5005, 5007]) {
        const hex = m.intel_quote.padEnd(10014, "0").slice(0, size * 2);
        await assert.rejects(check([{ ...m, intel_quote: hex }]));
    }
    const small = candidate(4);
    await assert.rejects(
        check([
            { ...small, intel_quote: small.intel_quote.padEnd(10012, "0") },
        ]),
    );
});

test("collateral diagnostics report only known services and bounded status codes", async () => {
    const { collateralFailure } = await import("../scripts/near-shape.mjs");
    const request = {
        origin: "https://kdsintf.amd.com",
        path: "/secret-hardware-id?nonce=secret",
    };
    const response = { statusCode: 429, headers: ["secret"] };
    assert.equal(collateralFailure({ request, response }), "AMD KDS HTTP 429");
    assert.equal(
        collateralFailure({ request, response: { statusCode: 200 } }),
        undefined,
    );
    assert.equal(
        collateralFailure({ request, response: { statusCode: "secret" } }),
        undefined,
    );
    assert.equal(
        collateralFailure({ request, error: Error("secret") }),
        "AMD KDS transport error",
    );
    request.origin = "https://api.trustedservices.intel.com";
    assert.equal(
        collateralFailure({ request, response }),
        "Intel PCS HTTP 429",
    );
    request.origin = "https://kdsintf.amd.com.invalid";
    assert.equal(collateralFailure({ request, response }), undefined);
});

test("live diagnostic reports stalls and HTTP failures before the verifier exits", async () => {
    const { watchVerification } = await import("../scripts/near-shape.mjs");
    const { channel } = await import("node:diagnostics_channel");
    const lines = [];
    const stop = watchVerification((line) => lines.push(line));
    const request = { origin: "https://kdsintf.amd.com", path: "/private" };
    const start = channel("undici:request:create");
    const headers = channel("undici:request:headers");
    try {
        start.publish({ request });
        start.publish({ request });
        assert.deepEqual(lines, ["Checking AMD KDS…"]);
        headers.publish({ request, response: { statusCode: 429 } });
        assert.equal(lines[1], "Collateral AMD KDS HTTP 429");
        start.publish({ request: { origin: "https://private.invalid" } });
    } finally {
        stop();
    }
    start.publish({
        request: { origin: "https://api.trustedservices.intel.com" },
    });
    assert.equal(lines.length, 2);
});

test("missing Intel evidence is distinct from a malformed quote and cannot authorize a replica", async (t) => {
    const { check, discoveryFailure } = await fixture(t);
    const empty = { ...candidate(4), intel_quote: "" };
    const missing = { ...candidate(5), intel_quote: undefined };
    await assert.rejects(
        check([empty, missing]),
        (err) => discoveryFailure(err) === 29,
    );
    const good = candidate(6);
    assert.equal((await check([empty, good])).signer, good.signing_address);
    await assert.rejects(
        check([{ ...good, intel_quote: "ff" }, missing]),
        (err) => discoveryFailure(err) === 60,
    );
});

function dstack(tag) {
    const base = candidate(5);
    return {
        ...base,
        intel_quote: "",
        dstack_attestation: tag,
        request_nonce: nonce.toString("hex"),
        signing_public_key: base.signing_address,
    };
}

test("dstack SNP and TDX require a verified launch, GPU and paired pins", async (t) => {
    const { check, attestApproved } = await fixture(t);
    const entry = dstack("01");
    const ev = await check([entry]);
    await assert.rejects(
        check([entry], candidate(1), {
            pinnedComposeHashes: ["ff".repeat(32)],
        }),
    );
    assert.equal(ev.platform, "dstack-snp");
    assert.equal(
        ev.launchHash,
        sha(
            Buffer.concat([
                Buffer.from("cell-dstack-snp-v1\0"),
                Buffer.alloc(48, 17),
            ]),
        ).toString("hex"),
    );
    const intel = await check([dstack(candidate(5).intel_quote)]);
    assert.equal(intel.platform, "dstack-tdx");
    assert.equal(intel.launchHash, (await check([candidate(5)])).launchHash);
    const row = {
        compose: ev.composeHash,
        gateway: ev.gateway.composeHash,
        modelLaunch: ev.launchHash,
        gatewayLaunch: ev.gateway.launchHash,
    };
    const policy = {
        model,
        ttl: 60000,
        compose: [row.compose],
        gateway: [row.gateway],
    };
    const select = () =>
        attestApproved(policy, (opts) => check([entry], candidate(1), opts));
    await assert.rejects(select());
    policy.deployments = [row];
    assert.equal((await select()).signer, entry.signing_address);
    row.modelLaunch = intel.launchHash;
    await assert.rejects(select());
    for (const tag of ["00", "02", "03", "04", "05", "06"])
        await assert.rejects(check([dstack(tag)]));
    for (const field of [
        "signing_public_key",
        "nvidia_payload",
        "request_nonce",
        "tls_cert_fingerprint",
    ]) {
        await assert.rejects(check([{ ...entry, [field]: undefined }]));
    }
});

test("the bundled NEAR SDK loads its WASM and rejects malformed dstack evidence offline", async () => {
    const sdk = await import("../model/near.bundle.mjs");
    const m = dstack("deadbeef");
    const attestation = sdk.modelAttestationFromDstack({
        signer: { signingAlgo: "ed25519", signingAddress: m.signing_address },
        signingPublicKey: m.signing_public_key,
        nonce: m.request_nonce,
        appCompose: "test",
        dstackAttestation: m.dstack_attestation,
        spkiFingerprint: m.tls_cert_fingerprint,
    });
    // No GPU payload here, so this SDK-only parser test cannot contact NRAS.
    await assert.rejects(
        sdk.verifyDirectModelAttestation({
            attestation,
            clientBinding: { nonce: m.request_nonce },
        }),
        (err) =>
            err.failure?.code === "quote.verification_failed" &&
            /invalid type/.test(err.cause?.message),
    );
});

test("KDS throttling stops replica fanout only after SDK retries fail", async (t) => {
    const { check, discoveryFailure } = await fixture(t);
    for (const [tag, code] of [
        ["07", 87],
        ["08", 88],
    ]) {
        await assert.rejects(
            check([dstack(tag), dstack("01")]),
            (err) =>
                discoveryFailure(err) === code &&
                !err.message.includes("private"),
        );
    }
    assert.equal((await check([dstack("09")])).platform, "dstack-snp");
});

test("dstack evidence never falls back to a standalone Intel quote", async (t) => {
    const { check, discoveryFailure } = await fixture(t);
    const good = candidate(4);
    const alternate = {
        ...dstack("deadbeef"),
        intel_quote: candidate(5).intel_quote,
    };
    for (const intel_quote of [alternate.intel_quote, "", undefined]) {
        await assert.rejects(
            check([{ ...alternate, intel_quote }]),
            (err) => discoveryFailure(err) === 80,
        );
    }
    assert.equal((await check([alternate, good])).signer, good.signing_address);
});

test("TDX v5 uses parsed report fields and distinct launch pins, v4 pins stay stable", async (t) => {
    const { check } = await fixture(t);
    const v4 = candidate(4);
    const legacy = await check([v4]);
    assert.equal(
        legacy.launchHash,
        sha(Buffer.from(v4.intel_quote, "hex").subarray(48, 520)).toString(
            "hex",
        ),
    );
    for (const type of [2, 3, 4]) {
        const v5 = candidate(4, type);
        const result = await check([v5], candidate(1, type));
        assert.equal(result.composeHash, legacy.composeHash);
        assert.notEqual(result.launchHash, legacy.launchHash);
        assert.notEqual(result.gateway.launchHash, legacy.gateway.launchHash);
        if (type !== 2) {
            const extended = await check([mutate(v5, 54 + 584)]);
            assert.notEqual(extended.launchHash, result.launchHash);
        }
        for (const offset of [
            0,
            2,
            4,
            48,
            50,
            54 + 120,
            54 + 184,
            54 + 185,
            54 + 472,
            54 + 520,
            54 + 552,
        ])
            await assert.rejects(check([mutate(v5, offset)]));
        await assert.rejects(
            check([{ ...v5, intel_quote: v5.intel_quote.slice(0, -2) }]),
        );
        await assert.rejects(
            check([{ ...v5, intel_quote: v5.intel_quote + "00" }]),
        );
    }
    await assert.rejects(check([candidate(1, 1)]));
});

test("diagnostic shows format and padding, never evidence or arbitrary text", async () => {
    const { shape, modelShape } = await import("../scripts/near-shape.mjs");
    const summary = modelShape(
        {
            intel_quote: "",
            model_name: model,
            signing_algo: "ed25519",
            amd_report: "secret",
            error: "private",
            "untrusted key": 1,
        },
        model,
    );
    assert.match(
        summary,
        /intel_quote empty, model match, Ed25519 true, amd_report string, error string, 1 other fields/,
    );
    assert.doesNotMatch(summary, /secret|private|untrusted/);
    const alternate = modelShape(
        { ...candidate(4), dstack_attestation: "sensitive" },
        model,
    );
    assert.match(alternate, /dstack_attestation string/);
    assert.doesNotMatch(alternate, /sensitive|TD report/);
    const raw = candidate(4, 3).intel_quote;
    assert.match(
        shape(raw),
        /v5, key 2, TEE 129, type 3, body 648, declared 1296, TD report/,
    );
    assert.match(shape(raw + "0000"), /zero padding/);
    assert.match(shape(raw + "0010"), /nonzero trailer/);
    assert.match(shape("0x" + raw), /prefixed/);
    assert.equal(shape("sensitive text"), "invalid hex");
    assert.equal(shape(""), "missing");
});

test("rolling gateways resample once and still require the entire approved tuple", async (t) => {
    const { check, renew, turnFailure } = await fixture(t);
    const original = candidate(4);
    const first = candidate(1),
        second = candidate(6);
    const ev = await check([original], first);
    const row = {
        compose: ev.composeHash,
        gateway: ev.gateway.composeHash,
        modelLaunch: ev.launchHash,
        gatewayLaunch: ev.gateway.launchHash,
    };
    const policy = {
        model,
        ttl: 60000,
        compose: [row.compose],
        gateway: [row.gateway],
        deployments: [row],
    };
    let calls = 0;
    const attempt = (gateways) =>
        renew(policy, (opts) => {
            assert.equal(opts.dcap, true);
            assert.deepEqual(opts.tcbStatuses, ["UpToDate"]);
            assert.equal(opts.nonce, undefined);
            return check([original, candidate(2)], gateways[calls++], opts);
        });
    assert.equal(
        (await attempt([second, first])).gateway.launchHash,
        row.gatewayLaunch,
    );
    assert.equal(calls, 2);
    calls = 0;
    await assert.rejects(
        attempt([second, second, first]),
        (e) => turnFailure(e, "attestation") === 91,
    );
    assert.equal(calls, 2);
    calls = 0;
    await assert.rejects(
        attempt([candidate(2), first]),
        (e) => turnFailure(e, "attestation") !== 91,
    );
    assert.equal(calls, 1);
    calls = 0;
    await assert.rejects(
        renew(policy, (opts) => {
            calls++;
            return check([dstack("07")], first, opts);
        }),
        (e) => turnFailure(e, "attestation") === 87,
    );
    assert.equal(calls, 1);
});
