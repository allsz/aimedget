"""Leitor passivo de bateria padrão HID (UsagePage 0x06/0x20 e 0x85/0x66): zero escrita, UPS ignorado, pulo no BT."""

import unittest
from unittest import mock

from app.services.battery import hid_standard, hid_win, service
from app.services.battery.models import KIND_KEYBOARD, KIND_MOUSE, KIND_OTHER


def _hid(vid=0x1234, pid=0x5678, page=0x01, usage=0x02, path=r"\\?\hid#vid_1234&pid_5678#7&1&0&0000#{x}",
         inp=8, out=0, feat=4, product="Generic Wireless Mouse", serial=""):
    return hid_win.HidInfo(path=path, vid=vid, pid=pid, usage_page=page, usage=usage,
                           input_len=inp, output_len=out, feature_len=feat, product=product, serial=serial)


def _cap(report_type=hid_win.HIDP_FEATURE, report_id=5, page=0x06, usage=0x20, lmin=0, lmax=100,
         link_page=0x01, link_usage=0x02):
    return hid_win.ValueCap(
        report_type=report_type, report_id=report_id, usage_page=page,
        usage_min=usage, usage_max=usage, logical_min=lmin, logical_max=lmax,
        bit_size=8, report_count=1, link_usage_page=link_page, link_usage=link_usage,
    )


class NormalizeTests(unittest.TestCase):
    def test_exact_percentage_range(self):
        self.assertEqual(hid_standard.normalize_percent(73, 0, 100), (73.0, False))
        self.assertEqual(hid_standard.normalize_percent(128, 0, 255), (50.0, False))

    def test_coarse_range_marked_approximate(self):
        self.assertEqual(hid_standard.normalize_percent(3, 0, 4), (75.0, True))
        self.assertEqual(hid_standard.normalize_percent(1, 0, 5), (20.0, True))

    def test_out_of_range_null_sentinel_rejected(self):
        self.assertIsNone(hid_standard.normalize_percent(255, 0, 100))
        self.assertIsNone(hid_standard.normalize_percent(-1, 0, 100))


class StandardHidReaderTests(unittest.TestCase):
    def test_feature_report_battery_strength_reads_without_any_writes(self):
        mouse = _hid()
        cap = _cap(report_type=hid_win.HIDP_FEATURE, report_id=5, page=0x06, usage=0x20, lmin=0, lmax=100)
        opened = []

        class FakeFeature:
            def __init__(self, info):
                opened.append(("feature", info.path))

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def get_feature(self, report_id):
                return bytes([report_id, 64])

            def set_feature(self, data):
                raise AssertionError("standard HID reader must never call set_feature")

        with mock.patch.object(hid_win, "FeatureHandle", FakeFeature):
            out = hid_standard.read_devices(
                [mouse],
                get_caps=lambda _i: [cap],
                parse_value=lambda _i, _rt, _up, _u, rep: rep[1],
            )

        self.assertEqual(len(out), 1)
        d = out[0]
        self.assertEqual((d.name, d.kind, d.percent, d.charging, d.approximate, d.source),
                         ("Generic Wireless Mouse", KIND_MOUSE, 64.0, False, False, hid_standard.SOURCE))
        self.assertEqual(opened, [("feature", mouse.path)])

    def test_input_report_listens_passively_with_write_false(self):
        kbd = _hid(usage=0x06, product="Generic Wireless Keyboard")
        cap = _cap(report_type=hid_win.HIDP_INPUT, report_id=9, page=0x06, usage=0x20, lmin=0, lmax=4,
                   link_page=0x01, link_usage=0x06)
        modes = []

        class FakeInput:
            def __init__(self, info, write=False):
                modes.append(write)
                self._queue = [bytes([2, 0]), bytes([9, 3])]

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self, timeout_ms):
                return self._queue.pop(0) if self._queue else None

            def write(self, data, timeout_ms=300):
                raise AssertionError("standard HID reader must never write")

        with mock.patch.object(hid_win, "HidHandle", FakeInput):
            out = hid_standard.read_devices(
                [kbd],
                get_caps=lambda _i: [cap],
                parse_value=lambda _i, _rt, _up, _u, rep: rep[1],
            )

        self.assertEqual(modes, [False])
        self.assertEqual([(d.name, d.kind, d.percent, d.approximate) for d in out],
                         [("Generic Wireless Keyboard", KIND_KEYBOARD, 75.0, True)])

    def test_battery_system_page_reads_charging_bit_and_skips_ups(self):
        dock = _hid(page=0x85, usage=0x01, product="Smart Peripheral")
        ups = _hid(vid=0x051D, pid=0x0002, page=0x84, usage=0x04, path=r"\\?\hid#ups#1#{x}", product="APC UPS")
        dock_cap = _cap(report_type=hid_win.HIDP_FEATURE, report_id=1, page=0x85, usage=0x66, lmin=0, lmax=100,
                        link_page=0x85, link_usage=0x01)
        ups_cap = _cap(report_type=hid_win.HIDP_FEATURE, report_id=1, page=0x85, usage=0x66, lmin=0, lmax=100,
                       link_page=0x84, link_usage=0x04)

        class FakeFeature:
            def __init__(self, info):
                self.info = info

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def get_feature(self, report_id):
                return bytes([report_id, 88, 1])

        def fake_parse(_i, _rt, up, u, rep):
            if (up, u) == (0x85, 0x66):
                return rep[1]
            if (up, u) == (0x85, 0x44):
                return rep[2]
            return None

        with mock.patch.object(hid_win, "FeatureHandle", FakeFeature):
            out = hid_standard.read_devices(
                [dock, ups],
                get_caps=lambda info: [dock_cap] if info is dock else [ups_cap],
                parse_value=fake_parse,
            )

        self.assertEqual([(d.name, d.kind, d.percent, d.charging) for d in out],
                         [("Smart Peripheral", KIND_OTHER, 88.0, True)])

    def test_unknown_vendor_without_battery_cap_is_never_opened(self):
        vendor_only = _hid(page=0xFF02, usage=0x02, product="Unknown 2.4G Dongle")
        with mock.patch.object(hid_win, "FeatureHandle", side_effect=AssertionError("must not open")), \
                mock.patch.object(hid_win, "HidHandle", side_effect=AssertionError("must not open")):
            self.assertEqual(hid_standard.read_devices([vendor_only], get_caps=lambda _i: []), [])

    def test_skip_vids_avoids_duplicating_dedicated_readers(self):
        logi = _hid(vid=0x046D, pid=0xC548, product="Logitech Receiver")
        cap = _cap()
        with mock.patch.object(hid_win, "FeatureHandle", side_effect=AssertionError("must skip")):
            self.assertEqual(hid_standard.read_devices([logi], skip_vids={0x046D}, get_caps=lambda _i: [cap]), [])

    def test_bluetooth_skip_includes_hid_standard_bt_device(self):
        bt_mouse = _hid(
            vid=0x1915, pid=0xEEEE,
            path=r"\\?\hid#{00001812-0000-1000-8000-00805f9b34fb}_dev_vid&021915_pid&eeee_rev&0001_aabbccddeeff&col01#9&1&0&0000#{4d1e}",
            product="BLE Mouse",
        )
        cap = _cap()

        class FakeFeature:
            def __init__(self, info):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def get_feature(self, report_id):
                return bytes([report_id, 55])

        with mock.patch.object(hid_win, "FeatureHandle", FakeFeature):
            devs = hid_standard.read_devices([bt_mouse], get_caps=lambda _i: [cap],
                                             parse_value=lambda _i, _rt, _up, _u, rep: rep[1])
        self.assertEqual(service.bluetooth_skip([bt_mouse], devs), {"aabbccddeeff"})


if __name__ == "__main__":
    unittest.main()
