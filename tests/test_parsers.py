import os
import tempfile
import time
import unittest
from datetime import datetime

from app.collector import Collector
from app.config import Settings
from app.routeros import (RawSnapshot, band_from_channel, cap_identity, parse_caps_log, parse_duration, parse_log_time,
                          parse_rate_mbps, parse_signal, parse_wifi_log)
from app.store import Store


class ParserTests(unittest.TestCase):
    def test_duration(self):
        self.assertEqual(parse_duration("1d2h3m4s"), 93784)
        self.assertEqual(parse_duration("5d7h23m15s"), 458595)
        self.assertEqual(parse_duration("00:05:12"), 312)
        self.assertEqual(parse_duration(None), 0)

    def test_signal_and_rate(self):
        self.assertEqual(parse_signal("-55"), -55)
        self.assertEqual(parse_signal("-55@HT20-7"), -55)
        self.assertEqual(parse_rate_mbps("866.7Mbps"), 866.7)
        self.assertEqual(parse_rate_mbps("1.2Gbps"), 1200.0)
        self.assertEqual(parse_rate_mbps("72200000"), 72.2)      # 7.25 returns raw bps
        self.assertEqual(parse_rate_mbps("54"), 54.0)
        self.assertEqual(band_from_channel("5300/ax/Ce/D"), "5 GHz")
        self.assertEqual(band_from_channel("2462/ax"), "2.4 GHz")
        self.assertEqual(cap_identity("cap-salemhaven02@F4:1E:57:C7:F6:98%*7"), "cap-salemhaven02")

    def test_wifi_log_725(self):
        p = parse_wifi_log("5E:47:23:71:DB:20@wifi1(SalemHaven) roamed to 5E:47:23:71:DB:20@cap-wifi2(SalemHaven), signal strength -67, channel 5300/ax/Ce/D")
        self.assertEqual((p["kind"], p["iface"], p["to_iface"], p["ssid"], p["signal"], p["channel"]),
                         ("roam", "wifi1", "cap-wifi2", "SalemHaven", -67, "5300/ax/Ce/D"))
        p = parse_wifi_log("5E:47:23:71:DB:20@cap-wifi1(SalemHaven) disconnected, didn't switch to better AP in time (steering), signal strength -74, channel 5785/ax/Ce")
        self.assertEqual(p["kind"], "disconnect")
        self.assertEqual(p["detail"], "didn't switch to better AP in time (steering)")
        self.assertEqual(p["signal"], -74)
        p = parse_wifi_log("AA:BB:CC:DD:EE:FF@cap-wifi1-virtual1(solidrock.network) connected, signal strength -58, channel 5785/ax/Ce")
        self.assertEqual((p["kind"], p["ssid"], p["iface"]), ("connect", "solidrock.network", "cap-wifi1-virtual1"))
        self.assertIsNone(parse_wifi_log("provision cap-salemhaven03@F4:1E:57:C7:F6:9C%*7 radio F4:1E:57:C7:F6:9D"))

    def test_wifi_log_legacy(self):
        p = parse_wifi_log("D8:3A:DD:11:22:33@cap-wifi1 disconnected, received deauth: sending station leaving (3), signal -64")
        self.assertEqual((p["kind"], p["detail"], p["signal"]), ("disconnect", "received deauth: sending station leaving (3)", -64))

    def test_caps_log(self):
        self.assertEqual(parse_caps_log("disconnected cap-salemhaven03@F4:1E:57:C7:F6:9C%*7, connection interrupted"),
                         {"identity": "cap-salemhaven03", "kind": "ap-down", "detail": "connection interrupted"})
        self.assertEqual(parse_caps_log("cap-salemhaven03@F4:1E:57:C7:F6:9C%*7 joined")["kind"], "ap-up")
        self.assertEqual(parse_caps_log("provision cap-salemhaven03@F4:1E:57:C7:F6:9C%*7 radio F4:1E:57:C7:F6:9D")["kind"], "log-other")

    def test_log_time(self):
        now = datetime(2026, 11, 28, 18, 0, 0)
        self.assertEqual(parse_log_time("2026-11-28 17:59:00", now), datetime(2026, 11, 28, 17, 59))
        self.assertEqual(parse_log_time("nov/28 17:59:00", now), datetime(2026, 11, 28, 17, 59))
        self.assertEqual(parse_log_time("17:59:00", now), datetime(2026, 11, 28, 17, 59))


def realistic_raw() -> RawSnapshot:
    """Shapes as RouterOS 7.25.2 (wifi package, L2 CAPsMAN) returns them over REST."""
    raw = RawSnapshot(identity="cap-salemhaven01", controller_address="cap-salemhaven01.salemhaven.internal")
    raw.resource = {"version": "7.25.2", "board-name": "cAP ax", "uptime": "5d7h51m57s"}
    raw.caps = [{".id": "*1", "address": "F4:1E:57:C7:F6:98%vlan255", "base-mac": "F4:1E:57:C7:F6:97",
                 "board-name": "cAPGi-5HaxD2HaxD", "common-name": "", "connected-time": "5d7h24m27s",
                 "identity": "cap-salemhaven02", "serial": "HJ40ACDDMRD", "state": "Ok", "uptime": "5d7h49m41s", "version": "7.25.2"}]
    raw.radios = [
        {".id": "*1", "bands": "5ghz-a:20mhz,5ghz-ax:20mhz,20/40/80mhz", "interface": "wifi1", "local": "true", "radio-mac": "F4:1E:57:C7:F6:E4"},
        {".id": "*2", "bands": "2ghz-g:20mhz,2ghz-ax:20mhz,20/40mhz", "interface": "wifi2", "local": "true", "radio-mac": "F4:1E:57:C7:F6:E5"},
        {".id": "*3", "bands": "5ghz-a:20mhz,5ghz-ax:20mhz", "cap": "cap-salemhaven02@F4:1E:57:C7:F6:98%*7", "interface": "cap-wifi1", "radio-mac": "F4:1E:57:C7:F6:99"},
    ]
    raw.configurations = [{".id": "*1", "name": "cfg-5g-ap01", "ssid": "SalemHaven", "channel": "ch5-ap01", "channel.band": "5ghz-ax"},
                          {".id": "*7", "name": "cfg-srn", "ssid": "solidrock.network", "datapath.vlan-id": "5"}]
    raw.channels = [{".id": "*1", "name": "ch5-ap01", "band": "5ghz-ax", "frequency": "5180,5260,5500"}]
    raw.interfaces = [
        {".id": "*1", "name": "wifi1", "bound": "true", "master": "true", "configuration": "cfg-5g-ap01", "configuration.ssid": "SalemHaven",
         "channel.band": "5ghz-ax", "radio-mac": "F4:1E:57:C7:F6:E4", "running": "true", "disabled": "false", "inactive": "false"},
        {".id": "*8", "name": "srn-5ghz", "bound": "true", "master": "false", "master-interface": "wifi1", "configuration.ssid": "solidrock.network",
         "mac-address": "00:00:00:00:00:00", "running": "false", "disabled": "false", "inactive": "false"},
        {".id": "*9", ".about": "operated by CAP F4:1E:57:C7:F6:98%vlan255, traffic processing on CAP", "name": "cap-wifi1", "bound": "true",
         "cap": "cap-salemhaven02@F4:1E:57:C7:F6:98%*7", "master": "true", "dynamic": "true", "configuration": "cfg-5g-ap02",
         "configuration.ssid": "SalemHaven", "channel.band": "5ghz-ax", "radio-mac": "F4:1E:57:C7:F6:99",
         "running": "false", "disabled": "false", "inactive": "false"},
        {".id": "*A", ".about": "operated by CAP F4:1E:57:C7:F6:98%vlan255, traffic processing on CAP", "name": "cap-wifi1-virtual1",
         "bound": "true", "master": "false", "master-interface": "cap-wifi1", "configuration": "cfg-srn",
         "configuration.ssid": "solidrock.network", "datapath.vlan-id": "5", "running": "false", "disabled": "false", "inactive": "false"},
    ]
    raw.monitors = {
        "wifi1": {"state": "running", "channel": "5500/ax/Ce/D", "registered-peers": "1", "tx-power": "21"},
        "srn-5ghz": {"state": "running", "channel": "5500/ax/Ce/D", "registered-peers": "0", "tx-power": "21"},
        "cap-wifi1": {"state": "running", "channel": "5785/ax/Ce", "registered-peers": "11", "tx-power": "24"},
        "cap-wifi1-virtual1": {"state": "running", "channel": "5785/ax/Ce", "registered-peers": "1", "tx-power": "24"},
    }
    raw.registrations = [
        {".id": "*19", "auth-type": "wpa3-psk", "authorized": "true", "band": "5ghz-ax", "bytes": "1713821,2730956", "interface": "cap-wifi1-virtual1",
         "last-activity": "0ms", "mac-address": "a2:11:22:33:44:01", "mfp": "true", "packets": "1,2", "rx-bits-per-second": "1112",
         "rx-rate": "1201000000", "signal": "-51", "ssid": "solidrock.network", "tx-bits-per-second": "680", "tx-rate": "866700000",
         "uptime": "5d7h23m15s", "vlan-id": "5"},
        {".id": "*26", "auth-type": "wpa2-psk", "authorized": "true", "band": "2ghz-n", "bytes": "1,2", "interface": "wifi2",
         "mac-address": "A2:11:22:33:44:20", "rx-rate": "72200000", "signal": "-79", "ssid": "SalemHaven", "tx-rate": "21700000",
         "uptime": "10s", "comment": "Thermostat"},
    ]
    return raw


class NormaliseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ.update(MT_MOCK="1", MT_DB_PATH=os.path.join(self.tmp.name, "t.db"), MT_NAMES_FILE="")
        self.settings = Settings.from_env()
        self.store = Store(self.settings.db_path)
        self.collector = Collector(self.settings, self.store, source=None)

    def tearDown(self):
        self.tmp.cleanup()

    def test_normalise_maps_everything(self):
        snap = self.collector.normalise(realistic_raw(), time.time())
        aps = {a["id"]: a for a in snap["aps"]}
        self.assertEqual(set(aps), {"cap-salemhaven01", "cap-salemhaven02"})
        self.assertTrue(aps["cap-salemhaven01"]["is_controller"])
        self.assertTrue(aps["cap-salemhaven02"]["online"])              # state "Ok"
        self.assertEqual(aps["cap-salemhaven02"]["board"], "cAPGi-5HaxD2HaxD")
        self.assertEqual(aps["cap-salemhaven02"]["transport"], "L2 via vlan255")
        ifs = {i["name"]: i for i in snap["interfaces"]}
        self.assertEqual(ifs["cap-wifi1"]["ap"], "cap-salemhaven02")
        self.assertEqual(ifs["cap-wifi1-virtual1"]["ap"], "cap-salemhaven02")   # slave inherits its master's AP
        self.assertTrue(ifs["cap-wifi1"]["running"])                            # monitor says running although running=false
        self.assertTrue(ifs["cap-wifi1-virtual1"]["running"])
        self.assertEqual(ifs["cap-wifi1"]["channel"], "5785/ax/Ce")
        self.assertEqual(ifs["wifi1"]["ap"], "cap-salemhaven01")                # local radio
        self.assertEqual(ifs["srn-5ghz"]["band"], "5 GHz")
        self.assertEqual(ifs["cap-wifi1-virtual1"]["vlan"], "5")
        clients = {c["mac"]: c for c in snap["clients"]}
        c1 = clients["A2:11:22:33:44:01"]
        self.assertEqual((c1["ap"], c1["tx_rate"], c1["rx_rate"], c1["proto"], c1["tx_bps"]), ("cap-salemhaven02", 866.7, 1201.0, "ax", 680))
        c2 = clients["A2:11:22:33:44:20"]
        self.assertEqual((c2["name"], c2["band"], c2["proto"], c2["quality"]), ("Thermostat", "2.4 GHz", "n", "weak"))
        ssids = {s["name"]: s for s in snap["ssids"]}
        self.assertEqual(ssids["SalemHaven"]["clients"], 1)
        self.assertEqual(ssids["solidrock.network"]["aps"], ["cap-salemhaven01", "cap-salemhaven02"])
        self.assertEqual(len([i for i in snap["issues"] if i["kind"] == "iface-down"]) if "issues" in snap else 0, 0)

    def _tick(self, raw, t, logs=()):
        raw.logs = list(logs)
        snap = self.collector.normalise(raw, t)
        self.collector._diff(snap, t)
        self.collector._first = False
        return snap

    def test_log_roam_is_authoritative_and_poll_is_suppressed(self):
        now = time.time()
        raw = realistic_raw()
        hist = [{".id": "*1", "time": "2026-11-28 09:58:15", "topics": "caps,info",
                 "message": "disconnected cap-salemhaven02@F4:1E:57:C7:F6:98%*7, connection interrupted"},
                {".id": "*2", "time": "2026-11-28 09:58:31", "topics": "caps,info", "message": "cap-salemhaven02@F4:1E:57:C7:F6:98%*7 joined"}]
        self._tick(raw, now, hist)                                 # bootstrap: history imported, nothing else
        self.assertEqual(self.collector.imported_history, 2)
        self.assertEqual([e["kind"] for e in self.store.events()], ["ap-up", "ap-down"])
        # thermostat roams controller -> cap02 and the router logs it
        raw.registrations[1]["interface"] = "cap-wifi1"
        roamlog = hist + [{".id": "*3", "time": datetime.fromtimestamp(now + 5).strftime("%Y-%m-%d %H:%M:%S"), "topics": "wireless,info",
                           "message": "A2:11:22:33:44:20@wifi2(SalemHaven) roamed to A2:11:22:33:44:20@cap-wifi1(SalemHaven), signal strength -67, channel 5785/ax/Ce"}]
        self._tick(raw, now + 5, roamlog)
        roams = self.store.events(kind="roam")
        self.assertEqual(len(roams), 1)                             # log event only, no duplicate from the poll diff
        self.assertEqual((roams[0]["source"], roams[0]["from_ap"], roams[0]["to_ap"], roams[0]["signal"], roams[0]["band"]),
                         ("log", "cap-salemhaven01", "cap-salemhaven02", -67, "5 GHz"))
        # a change the log did not report still produces a poll event
        raw.registrations[1]["interface"] = "wifi2"
        self._tick(raw, now + 10, roamlog)
        roams = self.store.events(kind="roam")
        self.assertEqual(len(roams), 2)
        self.assertEqual(roams[0]["source"], "poll")
        # steering kick: logged disconnect carries the reason; client vanishes -> no second disconnect
        raw.registrations.pop()
        kick = roamlog + [{".id": "*4", "time": datetime.fromtimestamp(now + 15).strftime("%Y-%m-%d %H:%M:%S"), "topics": "wireless,info",
                           "message": "A2:11:22:33:44:20@wifi2(SalemHaven) disconnected, didn't switch to better AP in time (steering), signal strength -74, channel 2412/ax"}]
        self._tick(raw, now + 15, kick)
        d = self.store.events(kind="disconnect")
        self.assertEqual(len(d), 1)
        self.assertEqual(d[0]["detail"], "didn't switch to better AP in time (steering)")
        self.assertEqual(self.store.roam_stats(now - 1)["A2:11:22:33:44:20"].get("steer"), 1)


if __name__ == "__main__":
    unittest.main()
