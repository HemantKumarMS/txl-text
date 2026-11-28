import unittest
import zlib

from research.tools.compare_conversations import (
    EXPERIMENT_MAGIC, EXTENDED_CLOCK_MODE, METHODS, best_column, partition, read_events, transition_codes,
    unpack_experiment,
)
from research.tools.compare_clock_wavelets import clock_parts, haar, pack, unpack
from txl_text import CODECS, HEADER


class ConversationTests(unittest.TestCase):
    def test_context_prediction_uses_only_previous_events_from_that_source(self):
        events = [0, 2, 1, 3, 0, 2, 1, 3, 0, 2, 1, 3]
        keys = [b"a", b"b"] * 6
        codes = transition_codes(events, keys, 4)
        self.assertEqual(list(codes[-4:]), [0, 0, 0, 0])
        restored, _ = read_events(transition_codes(codes, keys, 4, decode=True), 0, len(events))
        self.assertEqual(restored, events)
        with self.assertRaisesRegex(ValueError, "invalid conversation event"):
            transition_codes([0], [b"new source"], 4, decode=True)

    def test_experimental_archives_restore_interleaved_sources_and_irregular_rows(self):
        size = 160
        rows = [f"INFO\t{('daemon7', 'client22')[i % 2]}  {('start', 'stop')[i // 2 % 2]}"
                f" id={i:05d}\r".encode() for i in range(size)]
        rows += [b"", b"\xff\tpartial", b"last line"]
        data = b"\n".join(rows)
        verified = set()
        for method, payload, _ in partition(rows, 2):
            if method == "typed":
                continue
            checksum = zlib.crc32(data)
            header = HEADER.pack(EXPERIMENT_MAGIC, 0, METHODS.index(method), len(data), checksum)
            with self.subTest(method=method):
                self.assertEqual(unpack_experiment(header + CODECS[0].compress(payload)), data)
            verified.add(method)
        self.assertEqual(verified, set(METHODS[:3]))

    def test_wavelet_lanes_restore_negative_gaps_odd_counts_and_rollover(self):
        lane = (b"23:59:59,999 \n00:00:00,003 \n00:00:00,001 \n"
                b"literal\xff\n00:00:00,001 \n00:00:00,002 \n")
        flags, literals, clocks, deltas = clock_parts(lane, 2)
        for method, values in enumerate((deltas, haar(clocks), haar(deltas))):
            with self.subTest(method=method):
                self.assertEqual(unpack(pack(flags, literals, values, lane, 2, method)), lane)

    def test_extended_clock_can_win_and_keeps_millisecond_bytes(self):
        times = [f"00:{i // 60:02d}:{i % 60:02d},{i % 1000:03d} ".encode() for i in range(2500)]
        lane = b"\n".join(times)
        mode, payload = best_column(lane, False, True)
        self.assertEqual(mode, EXTENDED_CLOCK_MODE)
        self.assertEqual(unpack(payload), lane)
        rows = [b"host " + clock + b"message" for clock in times]
        data = b"\n".join(rows)
        method, payload, _ = next(partition(rows, 2, use_extended_clocks=True))
        header = HEADER.pack(EXPERIMENT_MAGIC, 0, METHODS.index(method), len(data), zlib.crc32(data))
        self.assertEqual(unpack_experiment(header + CODECS[0].compress(payload)), data)


if __name__ == "__main__":
    unittest.main()
