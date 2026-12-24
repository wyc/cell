import test from "node:test";
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
const src = new URL("../model/locked.mjs", import.meta.url);
test("discovery failures reveal only a known category", async () => {
    const { discoveryFailure } = await import(src);
    assert.equal(discoveryFailure(new Error("fetch failed")), 20);
    assert.equal(
        discoveryFailure(new Error("no model evidence for this model")),
        21,
    );
    assert.equal(discoveryFailure(new Error("NRAS nonce mismatch")), 22);
    assert.equal(discoveryFailure(new Error("attestation 429")), 27);
    assert.equal(discoveryFailure(new Error("attestation 503")), 28);
    assert.equal(discoveryFailure(new Error("attestation 403")), 24);
    assert.equal(discoveryFailure(new Error("attestation 503 secret")), 1);
    assert.equal(
        discoveryFailure(new Error("gateway TLS fingerprint mismatch")),
        25,
    );
    assert.equal(discoveryFailure(new Error("untrusted response body")), 1);
});
test("first use only proposes measured hashes after strict hardware checks", async () => {
    const { inspectDeployment } = await import(src);
    const model = "demo";
    const ev = {
        model,
        at: Date.now(),
        algo: "ed25519",
        signer: "ab".repeat(32),
        tcb: "UpToDate",
        gpu: { verified: true, devices: 1 },
        composeHash: "a".repeat(64),
        launchHash: "c".repeat(64),
        gateway: {
            tcb: "UpToDate",
            composeHash: "b".repeat(64),
            launchHash: "d".repeat(64),
        },
    };
    const result = await inspectDeployment(model, async (options) => {
        assert.deepEqual(options, {
            model,
            dcap: true,
            tcbStatuses: ["UpToDate"],
        });
        return ev;
    });
    assert.deepEqual(result, {
        model,
        compose: ev.composeHash,
        gateway: ev.gateway.composeHash,
        modelLaunch: ev.launchHash,
        gatewayLaunch: ev.gateway.launchHash,
    });
    for (const patch of [
        { model: "wrong" },
        { algo: "ecdsa" },
        { tcb: "OutOfDate" },
        { at: 0 },
        { gpu: { verified: false, devices: 1 } },
        { composeHash: "bad" },
        { gateway: { ...ev.gateway, tcb: "OutOfDate" } },
        { gateway: { ...ev.gateway, composeHash: "" } },
    ]) {
        await assert.rejects(
            inspectDeployment(model, async () => ({ ...ev, ...patch })),
        );
    }
});
test("reject the Acme-style marker in a tool transcript before forwarding", async () => {
    assert.ok(existsSync(src));
    const { screen } = await import(src);
    const marker = "ab".repeat(16);
    assert.throws(
        () =>
            screen({ messages: [{ content: "shell returned " + marker }] }, [
                marker,
            ]),
        /canary/,
    );
    screen({ messages: [{ content: "safe" }] }, [marker]);
});
test("require current CPU, GPU and approved workload", async () => {
    assert.ok(existsSync(src));
    const { checkEvidence } = await import(src);
    const policy = {
        model: "demo",
        compose: ["a"],
        gateway: ["b"],
        ttl: 60000,
    };
    const e = {
        model: "demo",
        composeHash: "a",
        gateway: { composeHash: "b", tcb: "UpToDate" },
        gpu: { verified: true, devices: 1 },
        at: Date.now(),
        tcb: "UpToDate",
        signer: "de".repeat(32),
    };
    checkEvidence(e, policy);
    for (const patch of [
        { tcb: null },
        { gpu: {} },
        { composeHash: "other" },
        { at: 0 },
        { at: Date.now() + 120000 },
    ])
        assert.throws(() => checkEvidence({ ...e, ...patch }, policy));
});
test("release streams only after terminal frame and receipt", async () => {
    assert.ok(existsSync(src));
    const { terminal } = await import(src);
    assert.throws(() => terminal(null, 3));
    assert.throws(() => terminal({ chunk_count: 2 }, 3));
    terminal({ chunk_count: 3 }, 3);
});
test("deny mismatched peer keys before sending the provider token", async () => {
    const { peerPin } = await import(src);
    assert.equal(typeof peerPin, "function");
    const { generateKeyPairSync } = await import("node:crypto");
    const pub = generateKeyPairSync("ed25519").publicKey;
    const pin = peerPin(pub);
    assert.match(pin, /^[0-9a-f]{64}$/);
    assert.notEqual(pin, peerPin(generateKeyPairSync("ed25519").publicKey));
});
test("buffered stream rejects truncation, provider aborts and a bad terminal count", async () => {
    const { events } = await import(src);
    assert.equal(typeof events, "function");
    const frame = (x) => "data: " + JSON.stringify(x) + "\n\n";
    const chunk = frame({ encrypted_event: "payload" });
    const end = frame({ encrypted_end: "end" });
    const done = "data: [DONE]\n\n";
    const open = (blob, kind, n, final) =>
        blob === "payload" ? { id: "one" } : { chunk_count: n };
    assert.deepEqual(events(Buffer.from(chunk + end + done), open), {
        id: "one",
        output: [{ id: "one" }],
    });
    for (const bad of [
        chunk,
        chunk + done,
        chunk + end,
        chunk + end + done + done,
        "event: error\n" + chunk + end + done,
        frame({ encrypted_event: "payload", encrypted_end: "end" }) +
            end +
            done,
        frame({ encrypted_event: "payload", id: "wrong" }) + end + done,
        chunk + frame({ encrypted_end: "end", id: "wrong" }) + done,
        chunk + frame({ encrypted_abort: "failed" }) + done,
        chunk + end + chunk + done,
    ])
        assert.throws(() => events(Buffer.from(bad), open));
    assert.throws(() =>
        events(Buffer.from(chunk + end + done), (blob) =>
            blob === "payload" ? { id: "one" } : { chunk_count: 0 },
        ),
    );
    for (const ids of [
        [null, null],
        ["one", "two"],
        ["one", ""],
    ]) {
        assert.throws(() =>
            events(Buffer.from(chunk + chunk + end + done), (blob, kind, n) =>
                kind === 2 ? { id: ids[n] } : { chunk_count: 2 },
            ),
        );
    }
});

test("load the bundled DCAP verifier without contacting a provider", async () => {
    const dcap = await import("../model/dcap.bundle.js");
    assert.equal(typeof dcap.getCollateralAndVerify, "function");
    for (const url of [dcap.INTEL_PCS_URL, dcap.PHALA_PCCS_URL]) {
        assert.equal(new URL(url).protocol, "https:");
    }
});

test("inference categories are bounded independently of remote text", async () => {
    const { turnFailure } = await import(src);
    assert.equal(turnFailure({ name: "TimeoutError" }, "provider"), 33);
    assert.equal(turnFailure({ code: "ERR_STREAM_PREMATURE_CLOSE" }, "response"), 110);
    assert.equal(turnFailure({ cause: { code: "ECONNRESET" } }, "response"), 109);
    assert.equal(turnFailure({ code: "ECONNRESET" }, "provider"), 36);
    assert.equal(turnFailure({ statusCode: 429 }, "provider"), 34);
    assert.equal(turnFailure({ statusCode: 401 }, "provider"), 35);
    assert.equal(turnFailure({ statusCode: 408 }, "provider"), 33);
    assert.equal(turnFailure({ statusCode: 503 }, "receipt"), 94);
    assert.equal(turnFailure(new Error("response too large"), "response"), 100);
    assert.equal(
        turnFailure(new Error("truncated stream"), "verification"),
        32,
    );
    assert.equal(turnFailure(new Error("private stuff"), "verification"), 32);
    assert.equal(turnFailure(new Error("some internal detail"), "policy"), 30);
    assert.equal(turnFailure(new Error("foo"), "attestation"), 37);
    const { EvidenceError, DstackError } = await import("../model/wire.mjs");
    for (const role of ["gateway", "model"]) {
        assert.equal(
            turnFailure(new EvidenceError(role, 0), "attestation"),
            38,
        );
        assert.equal(
            turnFailure(new EvidenceError(role, 7), "attestation"),
            39,
        );
        assert.equal(
            turnFailure(new EvidenceError(role, 8), "attestation"),
            37,
        );
    }
    assert.equal(turnFailure(new DstackError(81), "attestation"), 39);
    assert.equal(turnFailure(new DstackError(87), "attestation"), 87);
    assert.equal(turnFailure(new DstackError(90), "attestation"), 90);
    assert.equal(turnFailure(new DstackError(82), "attestation"), 37);
    assert.equal(turnFailure({ discoveryCode: 81 }, "attestation"), 37);
});

test("a reviewed deployment binds both configurations and both launch digests", async () => {
    const { checkEvidence, inspectDeployment } = await import(src);
    const ev = {
        model: "demo",
        algo: "ed25519",
        at: Date.now(),
        signer: "a".repeat(64),
        tcb: "UpToDate",
        gpu: { verified: true, devices: 1 },
        composeHash: "a".repeat(64),
        launchHash: "c".repeat(64),
        gateway: {
            tcb: "UpToDate",
            composeHash: "b".repeat(64),
            launchHash: "d".repeat(64),
        },
    };
    const { model, ...pins } = await inspectDeployment("demo", async () => ev);
    assert.equal(pins.modelLaunch, ev.launchHash);
    const policy = {
        model,
        ttl: 60000,
        compose: [pins.compose],
        gateway: [pins.gateway],
        deployments: [pins],
    };
    checkEvidence(ev, policy);
    assert.throws(() =>
        checkEvidence({ ...ev, launchHash: "0".repeat(64) }, policy),
    );
    assert.throws(() =>
        checkEvidence(
            { ...ev, gateway: { ...ev.gateway, launchHash: undefined } },
            policy,
        ),
    );
});

test("automatic rotation requires a catalog ID and complete hardware evidence", async () => {
    const { checkEvidence } = await import(src);
    const { rotationModels } = await import("../model/wire.mjs");
    const catalog = JSON.parse(
        readFileSync(new URL("../bin/near-models.json", import.meta.url)),
    );
    assert.deepEqual(
        rotationModels,
        Object.values(catalog).map((entry) => entry.model),
    );
    for (const model of rotationModels) {
        const p = {
            model,
            rotation: "near-hardware-v1",
            ttl: 3600000,
            compose: [],
            gateway: [],
        };
        const ev = {
            model,
            at: Date.now(),
            algo: "ed25519",
            signer: "1".repeat(64),
            tcb: "UpToDate",
            gpu: { verified: true, devices: 1 },
            composeHash: "a".repeat(64),
            launchHash: "b".repeat(64),
            gateway: {
                tcb: "UpToDate",
                tlsFingerprint: "2".repeat(64),
                composeHash: "c".repeat(64),
                launchHash: "d".repeat(64),
            },
        };
        checkEvidence(ev, p);
        for (const change of [
            { algo: "other" },
            { tcb: "bad" },
            { gpu: {} },
            { model: "other" },
            { at: 0 },
            { composeHash: "0".repeat(64) },
            { launchHash: undefined },
            { gateway: { ...ev.gateway, tcb: "bad" } },
            { gateway: { ...ev.gateway, tlsFingerprint: "" } },
            { gateway: { ...ev.gateway, launchHash: null } },
        ])
            assert.throws(() => checkEvidence({ ...ev, ...change }, p));
        assert.throws(() =>
            checkEvidence({ ...ev, model: "other" }, { ...p, model: "other" }),
        );
        assert.throws(() => checkEvidence(ev, { ...p, rotation: undefined }));
    }
});

test("receipt GETs tolerate a publication delay and never retry an invalid response", async () => {
    const { lookupReceipt } = await import(src);
    const attempts = [];
    const options = {
        completionId: "abc",
        authorization: "Bearer synthetic",
        fetch: async (url, init) => {
            assert.equal(url.pathname, "/v1/signature/abc");
            assert.equal(init.method ?? "GET", "GET");
            assert.equal(init.body, undefined);
            attempts.push(url.href);
            if (attempts.length === 1)
                throw Object.assign(Error(), { statusCode: 404 });
            if (attempts.length === 2)
                throw Object.assign(Error(), { code: "ECONNRESET" });
            return Response.json({ text: "fixture" });
        },
    };
    const sleep = async () => {};
    assert.deepEqual(await lookupReceipt(options, sleep), { text: "fixture" });
    assert.equal(attempts.length, 3);
    assert.equal(new Set(attempts).size, 1);
    for (const statusCode of [401, 403, 429, 500, 503, 404, 302]) {
        let calls = 0;
        await assert.rejects(
            lookupReceipt(
                {
                    ...options,
                    fetch: async () => {
                        calls++;
                        throw Object.assign(Error(), { statusCode });
                    },
                },
                sleep,
            ),
        );
        assert.equal(calls, [404, 503].includes(statusCode) ? 3 : 1);
    }
});

test("public-only connection lookup rejects an entire mixed answer set", async () => {
    const { filterAddresses } = await import("../model/wire.mjs");
    const answer = (address) => ({
        address,
        family: address.includes(":") ? 6 : 4,
    });
    const good = ["1.1.1.1", "2606:4700:4700::1111"].map(answer);
    assert.deepEqual(filterAddresses(good), good);
    for (const address of [
        "0.0.0.0",
        "127.0.0.1",
        "192.0.2.3",
        "10.2.1.3",
        "169.254.169.254",
        "100.64.0.1",
        "239.0.0.8",
        "198.18.0.1",
        "::1",
        "::ffff:7f00:1",
        "fc00::1",
        "fe80::1",
        "ff02::1",
        "2001:db8::1",
        "2002:7f00:1::",
    ])
        assert.throws(
            () => filterAddresses([...good, answer(address)]),
            /denied/,
        );
});

test("SDK collateral and attestation permit only fixed operations", async () => {
    const { evidenceEndpoint, providerEndpoint } =
        await import("../model/wire.mjs");
    const kds = "https://kdsintf.amd.com/vcek/v1/Turin/";
    const api = "https://cloud-api.near.ai/v1/";
    const intel = "https://api.trustedservices.intel.com/";
    const phala = "https://pccs.phala.network/";
    const nras = "https://nras.attestation.nvidia.com/";
    const model = "demo/model";
    const discovery =
        api +
        "attestation/report?model=demo%2Fmodel&provider=near&signing_algo=ed25519&include_tls_fingerprint=true&nonce=" +
        "a".repeat(64);
    for (const url of [
        kds + "crl",
        kds + "cert_chain",
        kds + "1".repeat(16) + "?fmcSPL=1&blSPL=1&teeSPL=1&snpSPL=1&ucodeSPL=1",
        kds +
            "c".repeat(128) +
            "?fmcSPL=1&blSPL=1&teeSPL=1&snpSPL=1&ucodeSPL=1",
        phala + "sgx/certification/v4/pckcrl?ca=platform&encoding=der",
        phala + "sgx/certification/v4/rootcacrl",
        intel + "tdx/certification/v4/tcb?fmspc=AABBCCDDEEFF",
        intel + "tdx/certification/v4/qe/identity?update=standard",
        "https://certificates.trustedservices.intel.com/IntelSGXRootCA.der",
        nras + ".well-known/jwks.json",
        discovery,
    ])
        assert.equal(evidenceEndpoint(url, {}, model).href, url);
    const gpu = nras + "v3/attest/gpu";
    assert.equal(
        evidenceEndpoint(gpu, { method: "POST", body: "{}" }, model).href,
        gpu,
    );
    for (const [url, init = {}] of [
        [kds + "crl?value=something"],
        [kds + "crl", { body: "{}" }],
        [kds + "crl", { headers: { authorization: "PRIVATE" } }],
        [gpu],
        [gpu, { method: "POST", body: "{}", headers: { cookie: "bad" } }],
        [discovery.replace("demo", "other")],
        [discovery + "&extra=yes"],
        ["http://certificates.trustedservices.intel.com/IntelSGXRootCA.der"],
        ["https://user@pccs.phala.network/sgx/certification/v4/rootcacrl"],
        [api + "chat/completions"],
        [api + "signature/123?signing_algo=ed25519"],
    ])
        assert.throws(() => evidenceEndpoint(url, init, model), /denied/);
    assert.doesNotThrow(() =>
        providerEndpoint(api + "chat/completions", "POST"),
    );
    assert.doesNotThrow(() =>
        providerEndpoint(api + "signature/req-1?signing_algo=ed25519", "GET"),
    );
    assert.throws(() => providerEndpoint(discovery, "GET"), /denied/);
    assert.throws(
        () =>
            providerEndpoint(api + "signature/..?signing_algo=ed25519", "GET"),
        /denied/,
    );
    assert.throws(
        () =>
            providerEndpoint(
                api + "signature/x%2Fy?signing_algo=ed25519",
                "GET",
            ),
        /denied/,
    );
    assert.throws(() => providerEndpoint(gpu, "POST"), /denied/);
});

test("evidence transport never follows redirects or forwards credentials", async (t) => {
    const { setupEvidenceTransport, publicLookup } =
        await import("../model/wire.mjs");
    const { default: https } = await import("node:https");
    const { syncBuiltinESMExports } = await import("node:module");
    const { EventEmitter } = await import("node:events");
    const { Readable } = await import("node:stream");
    const { channel } = await import("node:diagnostics_channel");
    const limits = channel("cell:kds:limit");
    const observed = [];
    const observe = (headers) => observed.push(headers);
    limits.subscribe(observe);
    const oldFetch = globalThis.fetch;
    const proxyKeys = [
        "HTTPS_PROXY",
        "https_proxy",
        "HTTP_PROXY",
        "http_proxy",
        "ALL_PROXY",
        "all_proxy",
        "NODE_USE_ENV_PROXY",
    ];
    const saved = { ...process.env };
    const original = https.request;
    t.after(() => {
        globalThis.fetch = oldFetch;
        https.request = original;
        syncBuiltinESMExports();
        limits.unsubscribe(observe);
        for (const key of proxyKeys) {
            delete process.env[key];
            if (saved[key] !== undefined) process.env[key] = saved[key];
        }
    });
    for (const key of proxyKeys) delete process.env[key];
    process.env.HTTPS_PROXY = "https://proxy.example";
    assert.throws(() => setupEvidenceTransport("fixture"), /denied/);
    delete process.env.HTTPS_PROXY;
    const attempts = [];
    const statuses = [302, 429, 200];
    https.request = (url, opts, callback) => {
        const req = new EventEmitter();
        req.end = (body) => {
            attempts.push({ url, opts, body });
            callback(
                Object.assign(Readable.from([Buffer.from("{}")]), {
                    statusCode: statuses.shift(),
                    headers: { location: "https://unapproved.example/" },
                    rawHeaders: ["retry-after", "180"],
                }),
            );
        };
        return req;
    };
    syncBuiltinESMExports();
    setupEvidenceTransport("fixture");
    const url = "https://kdsintf.amd.com/vcek/v1/Turin/crl";
    await assert.rejects(
        fetch(url, { headers: { authorization: "secret" } }),
        /denied/,
    );
    assert.equal(attempts.length, 0);
    await assert.rejects(fetch(url), /denied/);
    assert.equal(attempts.length, 1);
    assert.equal((await fetch(url)).status, 429);
    assert.deepEqual(observed, [["retry-after", "180"]]);
    assert.deepEqual(await (await fetch(url)).json(), {});
    for (const call of attempts) {
        assert.equal(call.url.href, url);
        assert.equal(call.body, undefined);
        assert.equal(call.opts.lookup, publicLookup);
        assert.equal(call.opts.agent, false);
        assert.deepEqual(call.opts.headers, { "accept-encoding": "identity" });
    }
});

test("shipped SDK and DCAP transports use only approved collateral routes", async (t) => {
    // Access the private fetch helpers in temporary copies of the exact release
    // bundles. No SDK verification function in the installed copy is replaced.
    const { mkdtemp, readFile, writeFile, rm } =
        await import("node:fs/promises");
    const { tmpdir } = await import("node:os");
    const { join } = await import("node:path");
    const { pathToFileURL } = await import("node:url");
    const { default: https } = await import("node:https");
    const { syncBuiltinESMExports } = await import("node:module");
    const { EventEmitter } = await import("node:events");
    const { Readable } = await import("node:stream");
    const { setupEvidenceTransport, publicLookup, attest } =
        await import("../model/wire.mjs");
    const dir = await mkdtemp(join(tmpdir(), "cell-sdk-"));
    const saved = { ...process.env };
    const oldFetch = globalThis.fetch;
    const oldRequest = https.request;
    const proxies = Object.keys(saved).filter((k) =>
        /^(all_proxy|http_proxy|https_proxy|node_use_env_proxy)$/i.test(k),
    );
    t.after(async () => {
        https.request = oldRequest;
        syncBuiltinESMExports();
        globalThis.fetch = oldFetch;
        for (const key of proxies) process.env[key] = saved[key];
        await rm(dir, { recursive: true, force: true });
    });
    for (const key of proxies) delete process.env[key];
    async function load(file, extra = "") {
        const copy = join(dir, file + ".mjs");
        const source = await readFile(
            new URL("../model/" + file, import.meta.url),
            "utf8",
        );
        await writeFile(
            copy,
            source +
                "\nexport const fixtureDCAP = require_collateral();\n" +
                extra,
        );
        return import(pathToFileURL(copy));
    }
    const sdk = await load(
        "near.bundle.mjs",
        "export {fetchSnpCollateral,createGpuEvidenceVerifier};",
    );
    const dcap = await load("dcap.bundle.js");
    const attempts = [];
    https.request = (url, options, callback) => {
        const req = new EventEmitter();
        req.end = (body) => {
            attempts.push({ url, options, body });
            const headers = {
                "sgx-pck-crl-issuer-chain": "fixture",
                "sgx-tcb-info-issuer-chain": "fixture",
                "sgx-enclave-identity-issuer-chain": "fixture",
            };
            const value = JSON.stringify({
                signature: "00",
                enclaveIdentity: {},
                tcbInfo: {},
            });
            callback(
                Object.assign(Readable.from([Buffer.from(value)]), {
                    statusCode: 200,
                    headers,
                    rawHeaders: [],
                }),
            );
        };
        return req;
    };
    syncBuiltinESMExports();
    setupEvidenceTransport("org/model");
    // Empty discovery and malformed GPU replies must never pass verification.
    await assert.rejects(attest({ model: "org/model", dcap: true }));
    await assert.rejects(
        sdk.createGpuEvidenceVerifier()(
            JSON.stringify({ nonce: "ab".repeat(32) }),
        ),
    );
    for (const suffix of [
        "crl",
        "cert_chain",
        "01".repeat(64) + "?fmcSPL=1&blSPL=2&teeSPL=3&snpSPL=4&ucodeSPL=5",
    ])
        await sdk.fetchSnpCollateral("/vcek/v1/Turin/" + suffix);
    await dcap.fixtureDCAP.getCollateralForFmspc(
        dcap.PHALA_PCCS_URL,
        "123456789ABC",
        "platform",
        false,
    );
    await sdk.fixtureDCAP.getCollateralForFmspc(
        dcap.INTEL_PCS_URL,
        "123456789ABC",
        "processor",
        false,
    );
    assert.equal(attempts.length, 14);
    assert.equal(
        attempts.filter(
            (a) => a.url.origin === "https://nras.attestation.nvidia.com",
        ).length,
        2,
    );
    for (const { url, options, body } of attempts) {
        assert.equal(options.lookup, publicLookup);
        assert.equal(options.headers.authorization, undefined);
        assert.equal(options.headers.cookie, undefined);
        if (url.pathname !== "/v3/attest/gpu") assert.equal(body, undefined);
    }
});

test("discovery retries once before submission and distinguishes outages", async () => {
    const { attestApproved, turnFailure } = await import(src);
    for (const reason of ["fetch failed", "attestation 503", "attestation 429", "bad quote"]) {
        const transient = ["fetch failed", "attestation 503"].includes(reason);
        let attempts = 0;
        const delays = [];
        const failure = new Error(reason);
        const run = () => attestApproved({ model: "fixture" }, async () => {
            attempts++;
            throw failure;
        }, async (ms) => delays.push(ms));
        await assert.rejects(run, failure);
        assert.equal(attempts, transient ? 2 : 1);
        assert.deepEqual(delays, transient ? [500] : []);
        assert.equal(turnFailure(failure, "attestation") === 111, transient);
        assert.notEqual(turnFailure(failure, "provider"), 111);
    }
});
