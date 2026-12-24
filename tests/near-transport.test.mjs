import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import {
    pinnedFetch,
    peerPin,
    turnFailure,
    lookupReceipt,
} from "../model/locked.mjs";
import { Agent, createServer } from "node:https";
import { X509Certificate } from "node:crypto";
import { execFileSync } from "node:child_process";
import assert from "node:assert/strict";
// Optional loopback test. No provider connection or real credential.
test(
    "one pinned connection per turn, with checked reconnects for receipt lookup",
    { timeout: 15000 },
    async () => {
        const dir = mkdtempSync(join(tmpdir(), "cell-tls-"));
        try {
            const certs = [1, 2].map((i) => {
                execFileSync(
                    "openssl",
                    [
                        "req",
                        "-x509",
                        "-newkey",
                        "ec",
                        "-pkeyopt",
                        "ec_paramgen_curve:prime256v1",
                        "-nodes",
                        "-days",
                        "1",
                        "-subj",
                        "/CN=localhost/OU=test" + i,
                        "-keyout",
                        i + ".key",
                        "-out",
                        i + ".crt",
                    ],
                    { cwd: dir, stdio: "pipe" },
                );
                return {
                    cert: readFileSync(join(dir, i + ".crt")),
                    key: readFileSync(join(dir, i + ".key")),
                };
            });
            const pin = peerPin(new X509Certificate(certs[0].cert).publicKey);
            for (const mode of ["reuse", "reconnect", "change", "drop"]) {
                const methods = [];
                let count = 0,
                    gets = 0;
                const server = createServer(certs[0], (req, res) => {
                    methods.push(req.method);
                    req.resume();
                    if (req.method === "POST") {
                        if (mode === "change")
                            server.setSecureContext(certs[1]);
                        if (mode === "change" || mode === "reconnect")
                            res.setHeader("Connection", "close");
                        res.end("synthetic");
                    } else if (mode === "drop" && gets++ === 0) {
                        res.destroy();
                    } else res.end('{"text":"fixture"}');
                });
                server.on("secureConnection", () => count++);
                const agent = new Agent({
                    keepAlive: true,
                    maxSockets: 1,
                    maxFreeSockets: 1,
                    maxCachedSessions: 0,
                });
                try {
                    await new Promise((res, rej) =>
                        server.once("error", rej).listen(0, "127.0.0.1", res),
                    );
                    // Only the test agent dials the ephemeral fixture. Keep Node's normal CA,
                    // hostname and Cell SPKI checks on each TLS handshake.
                    agent.createConnection = function (opts, cb) {
                        return Agent.prototype.createConnection.call(
                            this,
                            {
                                ...opts,
                                host: "127.0.0.1",
                                servername: "localhost",
                                port: server.address().port,
                                ca: certs.map((c) => c.cert),
                            },
                            cb,
                        );
                    };
                    const fetch = pinnedFetch(pin, agent);
                    const post = await fetch(
                        "https://cloud-api.near.ai/v1/chat/completions",
                        { method: "POST", body: "fixture" },
                    );
                    for await (const chunk of post.body)
                        assert.equal(chunk.toString(), "synthetic");
                    const receipt = lookupReceipt(
                        {
                            completionId: "demo",
                            authorization: "synthetic",
                            fetch,
                        },
                        async () => {},
                    );
                    if (mode === "change") {
                        await assert.rejects(
                            receipt,
                            (e) => turnFailure(e, "receipt") === 93,
                        );
                        assert.deepEqual(methods, ["POST"]);
                        assert.equal(count, 1);
                    } else {
                        assert.equal((await receipt).text, "fixture");
                        assert.equal(count, mode === "reuse" ? 1 : 2);
                        assert.deepEqual(
                            methods,
                            mode === "drop"
                                ? ["POST", "GET", "GET"]
                                : ["POST", "GET"],
                        );
                    }
                } finally {
                    agent.destroy();
                    server.close();
                }
            }
        } finally {
            rmSync(dir, { recursive: true, force: true });
        }
    },
);
