// Bundle the SDK's verification functions and embedded WASM for offline
// installation. The SDK never receives a prompt or API key.
export {
  createTdxQuoteVerifier,
  modelAttestationFromDstack,
  verifyDirectModelAttestation,
} from "@nearai/inference-sdk";

const [major, minor, patch] = process.versions.node.split(".").map(Number);
export const supportedNode =
  major > 24 || (major === 24 && (minor > 22 || (minor === 22 && patch >= 1)));
