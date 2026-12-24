import { createHash, randomBytes } from "node:crypto";
import { ed25519, x25519 } from "@noble/curves/ed25519.js";
import { hkdf } from "@noble/hashes/hkdf.js";
import { sha256 } from "@noble/hashes/sha2.js";
import { xchacha20poly1305 } from "@noble/ciphers/chacha.js";

import catalog from "../bin/near-models.json";

export const rotationModels = Object.freeze(
  Object.values(catalog).map((entry) => entry.model),
);

const ENDPOINT = "/v1/chat/completions";
const hashHex = (b: Uint8Array) => createHash("sha256").update(b).digest("hex");

function padmeLen(n: number): number {
  if (n <= 1) return n;
  const e = Math.floor(Math.log2(n));
  const s = Math.floor(Math.log2(e)) + 1;
  const z = e - s;
  if (z <= 0) return n;
  const step = 2 ** z;
  return Math.ceil(n / step) * step;
}

const paddedLen = (n: number, block: number) =>
  Math.ceil(Math.max(padmeLen(n), block) / block) * block;

interface Envelope {
  hex: string;
  shared: Uint8Array;
  nonce: Uint8Array;
}

function encryptRequest(
  inner: unknown,
  model: string,
  modelPubHex: string,
  replyPubHex: string,
  stream: boolean,
): Envelope {
  const json = Buffer.from(JSON.stringify(inner), "utf8");
  const nonce = randomBytes(16);
  const total = paddedLen(1 + 8 + 16 + 4 + json.length, 256);
  const frame = Buffer.alloc(total);
  frame[0] = 0x04;
  frame.writeBigUInt64BE(BigInt(Math.floor(Date.now() / 1000)), 1);
  Buffer.from(nonce).copy(frame, 9);
  frame.writeUInt32BE(json.length, 25);
  json.copy(frame, 29);

  const aad = Buffer.concat([
    Buffer.from("nearai-e2ee-request-v4"),
    Buffer.from([0x02]),
    Buffer.from(replyPubHex, "hex"),
    Buffer.from([0]),
    Buffer.from(ENDPOINT),
    Buffer.from([0]),
    Buffer.from(model),
    Buffer.from([0, stream ? 1 : 0]),
  ]);

  const mont = ed25519.utils.toMontgomery(Buffer.from(modelPubHex, "hex"));
  const ephemeral = randomBytes(32);
  const ephemeralPub = x25519.getPublicKey(ephemeral);
  const shared = x25519.getSharedSecret(ephemeral, mont);
  if (shared.every((b) => b === 0))
    throw new Error("non-contributory X25519 secret");
  const key = hkdf(
    sha256,
    shared,
    undefined,
    Buffer.from("ed25519_encryption"),
    32,
  );
  const cipherNonce = randomBytes(24);
  const ciphertext = xchacha20poly1305(key, cipherNonce, aad).encrypt(frame);

  return {
    hex: Buffer.concat([
      Buffer.from(ephemeralPub),
      cipherNonce,
      Buffer.from(ciphertext),
    ]).toString("hex"),
    shared,
    nonce: Buffer.from(nonce),
  };
}

// One decoder per reply. The response salt is fixed across its frames.
// Derive once, but authenticate every sequence number and final flag.
export function responseDecoder(
  shared: Uint8Array,
  replyPubHex: string,
  requestNonce: Uint8Array,
  stream: boolean,
) {
  const context = Buffer.concat([
    Buffer.from([2]),
    Buffer.from(replyPubHex, "hex"),
    Buffer.from([0]),
    requestNonce,
  ]);
  const info = Buffer.concat([
    Buffer.from("nearai-e2ee-response-key-v4"),
    context,
  ]);
  const decoder = new TextDecoder("utf-8", { fatal: true });
  let pinned: Buffer | undefined;
  let key: Uint8Array;
  let aad: Buffer;
  return (blobHex: string, kind: number, seq: number, final: boolean) => {
    if (
      typeof blobHex !== "string" ||
      blobHex.length % 2 ||
      !/^[0-9a-f]+$/i.test(blobHex)
    )
      throw new Error("invalid response blob");
    const raw = Buffer.from(blobHex, "hex");
    if (raw.length < 16 + 24 + 16) throw new Error("response blob too short");
    const salt = raw.subarray(0, 16);
    if (!pinned) {
      pinned = Buffer.from(salt);
      key = hkdf(sha256, shared, salt, info, 32);
      aad = Buffer.concat([
        Buffer.from("nearai-e2ee-response-v4"),
        context,
        Buffer.of(0),
        salt,
        Buffer.of(0),
        Buffer.from(ENDPOINT),
        Buffer.of(0, Number(stream), 0),
        Buffer.alloc(11), // kind, separator, sequence (u64), final
      ]);
    } else if (!salt.equals(pinned)) {
      throw new Error("response salt changed");
    }
    aad[aad.length - 11] = kind;
    aad.writeBigUInt64BE(BigInt(seq), aad.length - 9);
    aad[aad.length - 1] = Number(final);
    const frame = Buffer.from(
      xchacha20poly1305(key, raw.subarray(16, 40), aad).decrypt(
        raw.subarray(40),
      ),
    );
    if (frame.length < 4) throw new Error("truncated frame");
    const len = frame.readUInt32BE(0);
    const end = 4 + len;
    if (len === 0 || end > frame.length || frame.length !== paddedLen(end, 64))
      throw new Error("bad frame length");
    for (let i = end; i < frame.length; i++)
      if (frame[i] !== 0) throw new Error("non-zero padding");
    return JSON.parse(decoder.decode(frame.subarray(4, end)));
  };
}

export { encryptRequest, ed25519, ENDPOINT, hashHex };
export {
  EvidenceError,
  ReceiptError,
  attest,
  fetchReceipt,
  verifyReceipt,
  DEFAULT_API,
} from "./verify.ts";
export { DstackError } from "./dstack.ts";
export {
  evidenceEndpoint,
  filterAddresses,
  networkDenied,
  providerEndpoint,
  publicLookup,
  setupEvidenceTransport,
} from "./network.ts";
