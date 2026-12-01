#! /usr/bin/env python3
"""Unit tests for Features registry and -F/--feature CLI parsing."""

from contextlib import redirect_stderr, redirect_stdout
import io
from optparse import OptionParser, OptionValueError
import unittest

import Features
from Macro import Simulator


class _RaisingOptionParser(OptionParser):
  def error(self, msg):
    raise OptionValueError(msg)

  def exit(self, status=0, msg=None):
    raise SystemExit(status)


class FeaturesTest(unittest.TestCase):
  def _make_parser(self) -> OptionParser:
    parser = _RaisingOptionParser(add_help_option=False)
    Features.add_option_group(parser)
    return parser

  def test_registry_invariants(self):
    names = [f.name for f in Features.FEATURES]
    cli_names = [f.cli_name for f in Features.FEATURES]
    dep_flags = [flag for f in Features.FEATURES for flag, _ in f.deprecated_flags]

    self.assertEqual(len(names), len(set(names)), "Duplicate feature names")
    self.assertEqual(len(cli_names), len(set(cli_names)), "Duplicate CLI names")
    self.assertEqual(len(dep_flags), len(set(dep_flags)), "Duplicate deprecated flags")
    for f in Features.FEATURES:
      self.assertIsInstance(f.stage, Features.FeatureStage)
      self.assertIsInstance(f.default, bool)
      self.assertNotIn("-", f.name)
      self.assertNotIn("_", f.cli_name)
      if f.stage == Features.FeatureStage.DEPRECATED:
        self.assertFalse(f.default, f"Deprecated feature {f.name} should default to False")

  def test_defaults_and_presets(self):
    defaults = Features.default_feature_values()
    all_on = Features.all_on_feature_values()
    all_off = Features.all_off_feature_values()

    parser = self._make_parser()
    opts, _ = parser.parse_args([])
    for f in Features.FEATURES:
      self.assertEqual(getattr(opts, f.name), f.default)
      self.assertEqual(defaults[f.name], f.default)
      self.assertFalse(all_off[f.name])
      if f.stage == Features.FeatureStage.DEPRECATED:
        self.assertFalse(all_on[f.name])
      else:
        self.assertTrue(all_on[f.name])

    # Spot-check specific stages from the registry.
    self.assertEqual(Features.FEATURES_BY_NAME["only_record_configs"].stage, Features.FeatureStage.EXPERIMENTAL)
    self.assertEqual(Features.FEATURES_BY_NAME["zero_exponents_start"].stage, Features.FeatureStage.DEPRECATED)
    self.assertEqual(Features.FEATURES_BY_NAME["expint_add"].stage, Features.FeatureStage.EXPERIMENTAL)
    self.assertTrue(Features.FEATURES_BY_NAME["expint_add"].default)
    self.assertEqual(Features.FEATURES_BY_NAME["expint_mul"].stage, Features.FeatureStage.EXPERIMENTAL)
    self.assertTrue(Features.FEATURES_BY_NAME["expint_mul"].default)
    self.assertEqual(Features.FEATURES_BY_NAME["big_interval"].stage, Features.FeatureStage.STABLE)

  def test_enable_disable_single_comma_and_repeated(self):
    parser = self._make_parser()
    opts, _ = parser.parse_args(
      [
        "-F",
        "only-record-configs,no-const-blocks",
        "--feature=mod_iterated",
        "-F",
        "no-expint-add",
        "-F",
        "expint-add",  # last wins
      ]
    )
    self.assertTrue(opts.only_record_configs)
    self.assertFalse(opts.const_blocks)
    self.assertTrue(opts.mod_iterated)
    self.assertTrue(opts.expint_add)

  def test_all_and_none_special_tokens(self):
    parser = self._make_parser()
    opts_all, _ = parser.parse_args(["-F", "all"])
    self.assertTrue(opts_all.only_record_configs)
    self.assertTrue(opts_all.mod_iterated)
    self.assertTrue(opts_all.const_blocks)
    # Deprecated feature is excluded from -F all, but can be explicitly enabled.
    self.assertFalse(opts_all.zero_exponents_start)

    parser2 = self._make_parser()
    opts_all_plus, _ = parser2.parse_args(["-F", "all,no-only-record-configs,zero-exponents-start"])
    self.assertFalse(opts_all_plus.only_record_configs)
    self.assertTrue(opts_all_plus.zero_exponents_start)
    self.assertTrue(opts_all_plus.mod_iterated)

    parser3 = self._make_parser()
    opts_none, _ = parser3.parse_args(["-F", "none"])
    for f in Features.FEATURES:
      self.assertFalse(getattr(opts_none, f.name))

  def test_invalid_feature_raises(self):
    for bad in ("nonexistent", "no-nonexistent", "", "const-blocks,"):
      with self.subTest(bad=bad):
        parser = self._make_parser()
        with self.assertRaises(OptionValueError):
          parser.parse_args(["-F", bad])

  def test_list_features_prints_and_exits(self):
    parser = self._make_parser()
    buf = io.StringIO()
    with redirect_stdout(buf):
      with self.assertRaises(SystemExit) as ctx:
        parser.parse_args(["--list-features"])
    self.assertEqual(ctx.exception.code, 0)
    output = buf.getvalue()
    for f in Features.FEATURES:
      self.assertIn(f.cli_name, output)
      self.assertIn(f.stage.value, output)

  def test_deprecated_flags_work_with_warning(self):
    for spec in Features.FEATURES:
      for flag, target_val in spec.deprecated_flags:
        with self.subTest(flag=flag):
          parser = self._make_parser()
          stderr_buf = io.StringIO()
          with redirect_stderr(stderr_buf):
            opts, _ = parser.parse_args([flag])
          self.assertEqual(getattr(opts, spec.name), target_val)
          warning = stderr_buf.getvalue()
          self.assertIn(flag, warning)
          self.assertIn("deprecated", warning)
          expected_replacement = spec.cli_name if target_val else f"no-{spec.cli_name}"
          self.assertIn(f"-F {expected_replacement}", warning)

  def test_simulator_create_default_options_includes_features(self):
    opts = Simulator.create_default_options()
    for spec in Features.FEATURES:
      self.assertTrue(hasattr(opts, spec.name), f"Missing {spec.name} on default Simulator options")
      self.assertEqual(getattr(opts, spec.name), spec.default)


if __name__ == "__main__":
  unittest.main()
