"""
Central registry and CLI option handling for Simulator / Prover feature flags.

Feature Lifecycle
-----------------
1. Add experimental feature:
   Add a FeatureSpec to FEATURES with stage=FeatureStage.EXPERIMENTAL
   (default=False for opt-in experiments, or default=True for opt-out/removal
   experiments) and gate code behind `options.<name>`.
   It is immediately available via `-F <cli-name>` / `-F no-<cli-name>`,
   `--list-features`, and `Benchmark.py` (`feature`, `all_on`, `all_off`).
2. Benchmark:
   Compare via `Benchmark.py feature <cli-name>` (or `no-<cli-name>`).
3. Promote (or keep stable, or deprecate):
   - Promoted to new default (slated for future flag removal):
     set `stage=FeatureStage.PROMOTED` and update `default`.
   - Kept toggleable indefinitely due to trade-offs:
     set `stage=FeatureStage.STABLE`.
   - Failed / superseded experiment (slated for code removal):
     set `stage=FeatureStage.DEPRECATED`, `default=False`.
   Neither the CLI flag name nor the Python attribute name changes.
4. Retire:
   Delete the FeatureSpec entry from FEATURES and remove the dead code branch.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from optparse import OptionGroup, OptionParser, OptionValueError
import sys


class FeatureStage(Enum):
  """Lifecycle stage of a feature flag."""

  EXPERIMENTAL = "experimental"
  PROMOTED = "promoted"
  STABLE = "stable"
  DEPRECATED = "deprecated"


@dataclass(frozen=True)
class FeatureSpec:
  """Declarative specification for a single feature flag."""

  name: str
  stage: FeatureStage
  default: bool
  help: str
  requires_prover: bool = True
  deprecated_flags: tuple[tuple[str, bool], ...] = ()
  legacy_attr: str | None = None

  @property
  def cli_name(self) -> str:
    return self.name.replace("_", "-")


FEATURES: tuple[FeatureSpec, ...] = (
  FeatureSpec(
    name="limited_rules",
    stage=FeatureStage.PROMOTED,
    default=True,
    help="Allow limited (local-context) rules instead of forcing full-tape rules.",
    requires_prover=True,
    deprecated_flags=(("--no-limited-rules", False),),
  ),
  FeatureSpec(
    name="const_blocks",
    stage=FeatureStage.PROMOTED,
    default=True,
    help="Specialize depleted variable blocks to fixed constants during proofs.",
    requires_prover=True,
    deprecated_flags=(("--no-const-blocks", False),),
    legacy_attr="exp_const_blocks",
  ),
  FeatureSpec(
    name="mod_blocks",
    stage=FeatureStage.EXPERIMENTAL,
    default=False,
    help="Specialize symbolic variable moduli (parity) during proofs to handle Collatz/multi-step rules.",
    requires_prover=True,
  ),
  FeatureSpec(
    name="dynamic_blocks",
    stage=FeatureStage.EXPERIMENTAL,
    default=False,
    help="Use dynamic variable-length block tape encoding instead of a fixed block size.",
    requires_prover=False,
  ),
  FeatureSpec(
    name="only_record_configs",
    stage=FeatureStage.EXPERIMENTAL,
    default=False,
    help="Only save past configs to prover memory on record-breaking tape expansion steps.",
    requires_prover=True,
    deprecated_flags=(("--only-record-configs", True),),
  ),
  FeatureSpec(
    name="zero_exponents_start",
    stage=FeatureStage.DEPRECATED,
    default=False,
    help="Allow rules to start with 0-repetition blocks when safe.",
    requires_prover=True,
    deprecated_flags=(
      ("--exp-zero-exponents-start", True),
      ("--exp-zero-exponents", True),
    ),
    legacy_attr="exp_zero_exponents_start",
  ),
  FeatureSpec(
    name="zero_exponents_end",
    stage=FeatureStage.PROMOTED,
    default=True,
    help="Allow rules to end with (or reach) 0-repetition blocks.",
    requires_prover=True,
    deprecated_flags=(("--no-zero-exponents-end", False),),
    legacy_attr="exp_zero_exponents_end",
  ),
  FeatureSpec(
    name="mod_iterated",
    stage=FeatureStage.EXPERIMENTAL,
    default=False,
    help="Allow modular arithmetic on Iterated_Expression.",
    requires_prover=True,
    deprecated_flags=(("--exp-mod-iterated", True),),
    legacy_attr="exp_mod_iterated",
  ),
  FeatureSpec(
    name="expint_add",
    stage=FeatureStage.EXPERIMENTAL,
    default=True,
    help="Allow adding or subtracting two ExpInts.",
    requires_prover=False,
    deprecated_flags=(("--no-expint-add", False),),
  ),
  FeatureSpec(
    name="expint_mul",
    stage=FeatureStage.EXPERIMENTAL,
    default=True,
    help="Allow multiplying two ExpInts.",
    requires_prover=False,
    deprecated_flags=(("--no-expint-mul", False),),
  ),
  FeatureSpec(
    name="big_interval",
    stage=FeatureStage.STABLE,
    default=True,
    help="Use BigInterval for printing approximate values (otherwise uses approx_str).",
    requires_prover=False,
    deprecated_flags=(("--no-big-interval", False),),
    legacy_attr="use_big_interval",
  ),
)

FEATURES_BY_NAME: dict[str, FeatureSpec] = {f.name: f for f in FEATURES}
FEATURES_BY_CLI_NAME: dict[str, FeatureSpec] = {f.cli_name: f for f in FEATURES}


def default_feature_values() -> dict[str, bool]:
  """Return default boolean values for all registered features."""
  return {f.name: f.default for f in FEATURES}


def all_on_feature_values() -> dict[str, bool]:
  """Return feature map with all non-deprecated features enabled."""
  return {f.name: (f.stage != FeatureStage.DEPRECATED) for f in FEATURES}


def all_off_feature_values() -> dict[str, bool]:
  """Return feature map with all features disabled."""
  return {f.name: False for f in FEATURES}


def format_feature_list() -> str:
  """Format a human-readable table of all registered feature flags."""
  name_width = max(len(f.cli_name) for f in FEATURES)
  stage_width = max(len(f.stage.value) for f in FEATURES)
  lines = [
    f"{'Feature':<{name_width}}  {'Stage':<{stage_width}}  {'Default':<7}  Description",
    f"{'-' * name_width}  {'-' * stage_width}  {'-' * 7}  {'-' * 11}",
  ]
  for f in FEATURES:
    default_str = "on" if f.default else "off"
    lines.append(f"{f.cli_name:<{name_width}}  {f.stage.value:<{stage_width}}  {default_str:<7}  {f.help}")
  lines.append("")
  lines.append("Usage: -F <feature> to enable, -F no-<feature> to disable (comma-separated or repeated).")
  lines.append("Special tokens: -F all (enable all non-deprecated), -F none (disable all).")
  return "\n".join(lines)


def apply_feature_arg(values, raw_arg: str) -> None:
  """Parse a -F/--feature argument (possibly comma-separated) and apply it to `values`."""
  tokens = [t.strip() for t in raw_arg.split(",")]
  if not raw_arg.strip() or any(not t for t in tokens):
    raise OptionValueError(f"Empty feature name in {raw_arg!r}. Use --list-features to see valid names.")

  valid_names = ", ".join(f.cli_name for f in FEATURES)
  for raw_token in tokens:
    norm = raw_token.lower().replace("_", "-")
    if norm == "all":
      for name, enabled in all_on_feature_values().items():
        setattr(values, name, enabled)
      continue
    if norm == "none":
      for name, enabled in all_off_feature_values().items():
        setattr(values, name, enabled)
      continue

    if norm.startswith("no-"):
      cli_name = norm[3:]
      enabled = False
    else:
      cli_name = norm
      enabled = True

    spec = FEATURES_BY_CLI_NAME.get(cli_name)
    if spec is None:
      raise OptionValueError(f"Unknown feature {raw_token!r}. Valid features: {valid_names} (or 'all', 'none').")
    setattr(values, spec.name, enabled)


def add_option_group(parser: OptionParser) -> None:
  """Add Feature flags and Deprecated feature flags option groups to an OptionParser."""
  assert isinstance(parser, OptionParser)

  parser.set_defaults(**default_feature_values())

  def _feature_callback(option, opt_str, value, parser):
    apply_feature_arg(parser.values, value)

  def _list_features_callback(option, opt_str, value, parser):
    print(format_feature_list())
    parser.exit(0)

  def _deprecated_feature_callback(option, opt_str, value, parser, spec: FeatureSpec, target_val: bool):
    replacement = spec.cli_name if target_val else f"no-{spec.cli_name}"
    print(f"Warning: {opt_str} is deprecated; use -F {replacement}", file=sys.stderr)
    setattr(parser.values, spec.name, target_val)

  feat_group = OptionGroup(parser, "Feature flags")
  feat_names = ", ".join(f.cli_name for f in FEATURES)
  feat_group.add_option(
    "-F",
    "--feature",
    type="string",
    action="callback",
    callback=_feature_callback,
    metavar="FEATURE[,...]",
    help=(
      "Enable (<name>) or disable (no-<name>) feature flags, comma-separated or repeated. "
      f"Special: all, none. Available: {feat_names}. See --list-features for details."
    ),
  )
  feat_group.add_option(
    "--list-features",
    action="callback",
    callback=_list_features_callback,
    help="List all feature flags with their stage, default, and description, then exit.",
  )
  parser.add_option_group(feat_group)

  deprecated_entries = [(flag, spec, val) for spec in FEATURES for flag, val in spec.deprecated_flags]
  if deprecated_entries:
    dep_group = OptionGroup(parser, "Deprecated feature flags")
    for flag, spec, val in deprecated_entries:
      replacement = spec.cli_name if val else f"no-{spec.cli_name}"
      dep_group.add_option(
        flag,
        action="callback",
        callback=_deprecated_feature_callback,
        callback_args=(spec, val),
        help=f"[Deprecated: use -F {replacement}] {spec.help}",
      )
    parser.add_option_group(dep_group)
