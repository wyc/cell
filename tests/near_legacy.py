"""Historical policy fixtures. No installation or network access."""

MODEL = "deepseek-ai/DeepSeek-V4.1-Flash-1017-abliterated"
# Explicitly approved together from four reports. Never learn pins at install time.
PINS = {
    "compose": "b18b8dbec2fa098184d765e756b9a6d3773e992694ac476dce3610ba4005121e",
    "gateway": "f8d01d5b5d8ba4b1f594a7bb92a9283f339435fd1da044860febaa9dc4a95e5d",
    "modelLaunch": "8dc46dabfdde2ffe1dc598847e7fbfd117249e3a20b6be66820ecbe7a509f14c",
    "gatewayLaunch": "00a55b519e9d86820b2c7baf16a657f066d3f567a9610e072d475a5d92d057cf",
}
PRIOR = {k: [PINS[k]] for k in ("compose", "gateway")}
POLICY = {
    MODEL: dict(
        PRIOR, deployments=[PINS], ttl=3600000, requests=500, max_requests=10000
    )
}
MODEL_1214 = "deepseek-ai/DeepSeek-V4.1-Flash-1214-abliterated"
# The December 19 live SNP check matched both gateway values from 1017.
PINS_1214 = {
    "compose": "d82a5c1c19936b19b77d96e650870f7b32b55c4c1571d43d05e748c313eb524c",
    "gateway": PINS["gateway"],
    "modelLaunch": "4123d072bdc96aaf53ad6aa74e6d0319fa57dcdf4409019fcd040b5bb5fa15f2",
    "gatewayLaunch": PINS["gatewayLaunch"],
}
UPGRADE = {
    **POLICY,
    MODEL_1214: dict(
        POLICY[MODEL],
        compose=[PINS_1214["compose"]],
        deployments=[PINS_1214],
        incognito_for=["acme"],
    ),
}
