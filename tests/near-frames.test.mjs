// Synthetic NEAR v4 replies, independent of the worker's decoding path.
import { test } from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { hkdfSync, randomBytes } from "node:crypto";
import * as wire from "../model/wire.mjs";
import { events } from "../model/locked.mjs";

const require = createRequire(
    new URL("../model/package.json", import.meta.url),
);
const { xchacha20poly1305 } = await import(
    require.resolve("@noble/ciphers/chacha.js")
);

function fixture() {
    const shared = randomBytes(32);
    const reply = randomBytes(32);
    const requestNonce = randomBytes(16);
    const salt = randomBytes(16);
    const context = Buffer.concat([
        Buffer.from([2]),
        reply,
        Buffer.of(0),
        requestNonce,
    ]);
    function packet(seq, payload, kind = 2, responseSalt = salt) {
        const nonce = randomBytes(24);
        const key = Buffer.from(
            hkdfSync(
                "sha256",
                shared,
                responseSalt,
                Buffer.concat([
                    Buffer.from("nearai-e2ee-response-key-v4"),
                    context,
                ]),
                32,
            ),
        );
        const index = Buffer.alloc(8);
        index.writeBigUInt64BE(BigInt(seq));
        const aad = Buffer.concat([
            Buffer.from("nearai-e2ee-response-v4"),
            context,
            Buffer.of(0),
            responseSalt,
            Buffer.from("\0/v1/chat/completions"),
            Buffer.of(0, 1, 0, kind, 0),
            index,
            Buffer.of(Number(kind !== 2)),
        ]);
        const data = Buffer.from(JSON.stringify(payload));
        assert.ok(data.length <= 60);
        const frame = Buffer.alloc(64);
        frame.writeUInt32BE(data.length);
        data.copy(frame, 4);
        const encrypted = xchacha20poly1305(key, nonce, aad).encrypt(frame);
        return Buffer.concat([responseSalt, nonce, encrypted]).toString("hex");
    }
    const open = () =>
        wire.responseDecoder(shared, reply.toString("hex"), requestNonce, true);
    return { packet, open };
}

test("authenticated stream decodes each frame in sequence", () => {
    const { packet, open } = fixture();
    const n = process.env.CELL_FRAME_BENCH ? 4096 : 8;
    const stream = [];
    for (let i = 0; i < n; i++) {
        const blob = packet(i, { id: "demo", choices: [{ text: "one" }] });
        stream.push('data: {"encrypted_event":"' + blob + '"}\n\n');
    }
    stream.push(
        'data: {"encrypted_end":"' +
            packet(n, { chunk_count: n }, 3) +
            '"}\n\ndata: [DONE]\n\n',
    );
    const raw = Buffer.from(stream.join(""));
    const samples = [];
    for (let j = 0; j < (process.env.CELL_FRAME_BENCH ? 9 : 1); j++) {
        const start = performance.now();
        const result = events(raw, open());
        samples.push(performance.now() - start);
        assert.equal(result.id, "demo");
        assert.equal(result.output.length, n);
    }
    if (samples.length > 1)
        console.log(
            "4096 frames, median ms",
            samples.sort((a, b) => a - b)[4].toFixed(1),
        );
});

test("a decoder binds every frame to this response, position and terminal flag", () => {
    const { packet, open } = fixture();
    const blob = packet(0, { id: "demo" });
    const decode = open();
    assert.equal(decode(blob, 2, 0, false).id, "demo");
    assert.throws(() =>
        decode(packet(1, { id: "demo" }, 2, randomBytes(16)), 2, 1, false),
    );
    assert.throws(() => decode(blob, 2, 1, false));
    assert.throws(() => decode(blob, 3, 0, true));
    assert.throws(() => decode(blob + "z", 2, 0, false));
    assert.throws(() => fixture().open()(blob, 2, 0, false));
});
