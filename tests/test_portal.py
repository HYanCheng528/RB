from hotspot_radar.portal import (
    NEW_TOKEN_V6_SELECTOR,
    ZERO_ADDRESS,
    build_launch_params,
    decode_new_token_v6,
    encode_new_token_v6,
)


def test_launch_parameters_round_trip():
    params = build_launch_params(
        name="Sample Token",
        symbol="SAMPLE",
        metadata_cid="bafy-sample",
        beneficiary="0x" + "12" * 20,
        salt=bytes.fromhex("34" * 32),
        quote_amount_wei=0,
        tax_rate_bps=100,
    )

    calldata = encode_new_token_v6(params)
    decoded = decode_new_token_v6(calldata)

    assert calldata.startswith(NEW_TOKEN_V6_SELECTOR)
    assert decoded[0] == "Sample Token"
    assert decoded[1] == "SAMPLE"
    assert decoded[6].lower() == ZERO_ADDRESS.lower()
