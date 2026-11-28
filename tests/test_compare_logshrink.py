import unittest

from research.tools.compare_logshrink import apply_correction, correction, package, unpackage


class LogShrinkComparisonTests(unittest.TestCase):
    def test_patch_package_preserves_original_bytes(self):
        decoded = b"one\nleading value trailing\n003\nfour\n"
        original = b"one\r\n leading value  trailing\r\n0003\r\nfour"
        sidecar = correction(original, decoded)
        self.assertIsNotNone(sidecar)
        blocks = [b"a", b"b"]
        templates = [b"header", b"template"]
        archive = package(blocks, templates, sidecar)
        restored_blocks, restored_templates, restored_sidecar = unpackage(archive)
        self.assertEqual(restored_blocks, blocks)
        self.assertEqual(restored_templates, templates)
        self.assertEqual(apply_correction(decoded, restored_sidecar), original)

    def test_only_newline_changes_need_no_line_patches(self):
        decoded = b"first\nsecond\n"
        original = b"first\r\nsecond"
        marker = correction(original, decoded)
        self.assertEqual(len(marker), 1)
        self.assertEqual(apply_correction(decoded, marker), original)
        self.assertIsNone(correction(b"first\nextra\nsecond\n", decoded))


if __name__ == "__main__":
    unittest.main()
