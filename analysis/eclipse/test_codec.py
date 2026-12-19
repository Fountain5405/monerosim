"""Levin codec round trip: serialize a handshake body, parse it back, check the fields."""
import struct

from agents import levin_lib as L


def _roundtrip():
    sec = {
        "node_data": L.basic_node_data(L.NETWORK_ID_MAINNET, 18080, 0xDEADBEEF),
        "payload_data": L.core_sync_data(1, 1, b"\x00" * 32, 1),
        "local_peerlist_new": ("arr_obj", [
            L.peerlist_entry("181.0.0.10", 18080, peer_id=5, last_seen=123),
            L.peerlist_entry("105.0.0.10", 18081),
        ]),
    }
    blob = L.serialize(sec)
    return blob, L.parse(blob)


def test_levin_section_round_trips():
    blob, d = _roundtrip()
    assert sorted(d) == ["local_peerlist_new", "node_data", "payload_data"]
    nd = d["node_data"]
    assert len(nd["network_id"]) == 16
    assert nd["my_port"] == 18080 and nd["peer_id"] == 0xDEADBEEF
    pl = d["local_peerlist_new"]
    assert len(pl) == 2
    mip = pl[0]["adr"]["addr"]["m_ip"]
    assert ".".join(str((mip >> (8 * k)) & 0xFF) for k in range(4)) == "181.0.0.10"
    assert pl[0]["adr"]["addr"]["m_port"] == 18080


def test_levin_header_packs_to_33_bytes_with_the_signature():
    blob, _ = _roundtrip()
    hdr = L.pack_header(L.COMMAND_HANDSHAKE, len(blob), L.LEVIN_PACKET_RESPONSE,
                        return_code=1, expect_response=False)
    sig, cb, hr, cmd, rcode, flags, ver = struct.unpack("<QQBiiII", hdr)
    assert len(hdr) == 33
    assert sig == L.LEVIN_SIGNATURE and cb == len(blob) and cmd == L.COMMAND_HANDSHAKE
