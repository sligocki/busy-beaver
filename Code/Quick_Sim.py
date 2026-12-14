#! /usr/bin/env python3
"""
A TM simulator with a variety of advanced features, options, and output
formats.
"""

import time
from optparse import OptionParser

import Exp_Int
import Halting_Lib
import IO
import io_pb2
import TM_Print
from NatExpr import approx_and_full_str
from Macro import Block_Finder, Proof_System, Simulator, Turing_Machine


def run(machine, block_size, back, options):
  # Construct Machine (Backsymbol-k-Block-Macro-Machine or Variable-Block-Macro-Machine)
  if getattr(options, "dynamic_blocks", False):
    max_bs = getattr(options, "dynamic_max_block_size", 8)
    machine = Turing_Machine.Variable_Block_Macro_Machine(machine, max_block_size=max_bs)
  else:
    # If no explicit block-size given, use heuristics to find one.
    if not block_size:
      bf_info = io_pb2.BlockFinderInfo()
      bf_info.parameters.compression_search_loops = options.bf_loops
      bf_info.parameters.mult_sim_loops = options.bf_loops
      bf_info.parameters.max_block_mult = options.max_block_mult
      bf_info.parameters.block_mult = options.block_mult
      bf_info.parameters.max_block_size = 0  # No max for Quick_Sim
      Block_Finder.block_finder(machine, options, bf_info.parameters, bf_info.result)
      block_size = bf_info.result.best_block_size

    # Do not create a 1-Block Macro-Machine (just use base machine)
    if block_size != 1:
      machine = Turing_Machine.Block_Macro_Machine(machine, block_size)
  if back:
    machine = Turing_Machine.Backsymbol_Macro_Machine(machine)

  global sim  # For debugging, especially with --manual
  sim = Simulator.Simulator(machine, options)

  if options.manual:
    return  # Lets us run the machine manually. Must be run as python -i Quick_Sim.py
  use_big_interval = getattr(options, "big_interval", True)
  sim.use_big_interval = False
  try:
    if options.quiet or options.verbose:  # Note verbose prints inside sim.step()
      if options.verbose:
        sim.verbose_print()

      while sim.op_state == Turing_Machine.RUNNING and (options.max_loops == 0 or sim.total_loops < options.max_loops):
        sim.step(max_loops=options.max_loops)
    else:
      last_print_time = time.time()
      sim.print_self()

      while sim.op_state == Turing_Machine.RUNNING and (options.max_loops == 0 or sim.total_loops < options.max_loops):
        chunk = 1_000
        if options.max_loops:
          chunk = min(chunk, options.max_loops - sim.total_loops)
        sim.loop_run(chunk, max_loops=options.max_loops)

        cur_time = time.time()
        if cur_time - last_print_time >= options.print_time:
          sim.print_self()
          last_print_time = cur_time
          if options.freeze_prover:
            sim.prover.frozen = True
  finally:
    sim.use_big_interval = use_big_interval
    sim.print_self()

  print()
  if sim.op_state in (Turing_Machine.HALT, Turing_Machine.UNDEFINED):
    if sim.op_state == Turing_Machine.HALT:
      print("Turing Machine Halted")
    else:
      print("Turing Machine reached Undefined transition")
      print("State: ", sim.op_details[0][1])
      print("Symbol:", sim.op_details[0][0])
    print()
    use_big_interval = getattr(options, "big_interval", True)
    if sim.compute_steps:
      print(
        "Steps:   ",
        approx_and_full_str(sim.step_num, max_chars=options.max_print_chars, use_big_interval=use_big_interval),
      )
    print(
      "Nonzeros:",
      approx_and_full_str(sim.get_nonzeros(), max_chars=options.max_print_chars, use_big_interval=use_big_interval),
    )
    print(
      "Max Span:",
      approx_and_full_str(sim.get_max_span(), max_chars=options.max_print_chars, use_big_interval=use_big_interval),
    )
    if options.latex:
      print()
      print(Exp_Int.tex_formula(sim.get_nonzeros()))
  elif sim.op_state == Turing_Machine.INF_REPEAT:
    bb_status = io_pb2.BBStatus()
    Halting_Lib.set_inf_recur(
      bb_status,
      states_to_ignore=sim.inf_recur_states,
      states_last_seen=sim.states_last_seen,
    )
    print()
    print("Turing Machine proven Infinite")
    print("Reason:", io_pb2.InfReason.Name(sim.inf_reason))
    print("Quasihalt:")
    print(bb_status.quasihalt_status)
  elif sim.op_state == Turing_Machine.EXPRESSION_TOO_COMPLEX:
    print()
    print("Expression too complex")
    print("Info:", sim.op_details[0] if sim.op_details else "")
  elif sim.op_state == Turing_Machine.OVER_LOOPS:
    print()
    if len(sim.op_details) == 2:
      delta_loop, remaining_loops = sim.op_details
      print(
        "Maximum number of loops (%d) would be exceeded (used %d, proof needs %d)"
        % (options.max_loops, sim.total_loops, delta_loop)
      )
    else:
      print("Maximum number of loops (%d) reached (%d loops)" % (options.max_loops, sim.total_loops))
  elif options.max_loops and sim.total_loops >= options.max_loops:
    print()
    if sim.total_loops == options.max_loops:
      print("Maximum number of loops (%d) reached" % (options.max_loops,))
    else:
      print("Maximum number of loops (%d) exceeded (%d)" % (options.max_loops, sim.total_loops))
  else:
    print()
    print("Unexpected sim exit condition:", sim.op_state, sim.op_details)

  if options.print_macro_ttable and isinstance(machine, Turing_Machine.Macro_Machine):
    macro_states = set()
    macro_symbols = set()
    for macro_symbol_in, macro_state_in, macro_dir_in in machine.trans_table.keys():
      macro_states.add((macro_state_in, macro_dir_in))
      macro_symbols.add(macro_symbol_in)

    macro_states = sorted(macro_states)
    macro_symbols = sorted(macro_symbols)
    table = [["" for _ in range(len(macro_symbols) + 1)] for _ in range(len(macro_states) + 1)]
    for y, macro_symbol in enumerate(macro_symbols):
      table[0][y + 1] = str(macro_symbol)
    for x, (macro_state, dir) in enumerate(macro_states):
      state_dir_str = macro_state.print_with_dir(dir)
      if dir == Turing_Machine.RIGHT:
        table[x + 1][0] = " %s>" % (state_dir_str,)
      else:
        assert dir == Turing_Machine.LEFT, dir
        table[x + 1][0] = "<%s " % (state_dir_str,)

    num_trans = 0
    for x, (macro_state_in, dir_in) in enumerate(macro_states):
      for y, macro_symbol_in in enumerate(macro_symbols):
        if (macro_symbol_in, macro_state_in, dir_in) in machine.trans_table:
          trans = machine.trans_table[(macro_symbol_in, macro_state_in, dir_in)]
          state_dir_out_str = trans.state_out.print_with_dir(trans.dir_out)
          if trans.dir_out == Turing_Machine.RIGHT:
            table[x + 1][y + 1] = "%s %s> [%d]" % (
              trans.symbol_out,
              state_dir_out_str,
              trans.num_base_steps,
            )
          else:
            assert trans.dir_out == Turing_Machine.LEFT, trans
            table[x + 1][y + 1] = "<%s %s [%d]" % (
              state_dir_out_str,
              trans.symbol_out,
              trans.num_base_steps,
            )
          num_trans += 1

    print()
    print(
      "Macro Machine TTable (%d states, %d symbols, %d transitions) [n] is base steps per transition:"
      % (len(macro_states), len(macro_symbols), num_trans)
    )
    print(table_to_str(table))


def table_to_str(table):
  max_cell_width = max(max(len(cell) for cell in row) for row in table)
  cell_width = max_cell_width + 2

  t_str = ""
  for row in table:
    for cell in row:
      t_str += "| %*s " % (cell_width, cell)
    t_str += "|\n"

  return t_str


if __name__ == "__main__":
  # Parse command line options.
  usage = "usage: %prog [options] tm"
  parser = OptionParser(usage=usage)
  # TODO: One variable for different levels of verbosity.
  # TODO: Combine optparsers from MacroMachine, Enumerate and here.
  parser.add_option("-q", "--quiet", action="store_true", help="Brief output")
  parser.add_option(
    "-v",
    "--verbose",
    action="store_true",
    help="Print step-by-step information from simulator and prover (Overrides other --verbose-* flags).",
  )

  parser.add_option(
    "--max-loops",
    type=int,
    default=0,
    help="Specify a maximum number of loops (0 for infinite). [Default: %default]",
  )
  parser.add_option(
    "--bf-loops",
    type=int,
    default=10_000,
    help="Number of steps to run Block Finder. [Default: %default]",
  )
  parser.add_option(
    "--freeze-prover",
    action="store_true",
    help="Stop trying to prove new rules after first print.",
  )

  parser.add_option(
    "--start-state",
    "-s",
    default="A",
    help="Override start state [Default %default].",
  )

  parser.add_option(
    "--print-time",
    type=float,
    default=5.0,
    metavar="SECONDS",
    help="Print update every SECONDS [Default %default].",
  )
  parser.add_option("--print-macro-ttable", action="store_true")
  parser.add_option(
    "--max-print-chars",
    type=int,
    default=10_000,
    help="Maximum characters to print for final Steps/Nonzeros formulas (0 for unlimited) [Default: %default].",
  )
  parser.add_option(
    "--print-full-result",
    action="store_const",
    const=0,
    dest="max_print_chars",
    help="Print the full final Steps/Nonzeros formulas regardless of length.",
  )
  parser.add_option("--latex", action="store_true", help="Print score in LaTeX math format")

  parser.add_option(
    "--manual",
    action="store_true",
    help="Don't run any simulation, just set up simulator "
    "and quit. (Run as python -i Quick_Sim.py to interactively "
    "run simulation.)",
  )

  Simulator.add_option_group(parser, default_prover_level=Proof_System.MAX_PROVER_LEVEL)
  Block_Finder.add_option_group(parser)

  (options, args) = parser.parse_args()

  options.verbose_block_finder = True
  if options.quiet:
    options.verbose_simulator = False
    options.verbose_prover = False
  elif options.verbose:
    options.verbose_simulator = True
    options.verbose_prover = True

  if len(args) != 1:
    parser.error("Must have at least one argument, machine_file")
  machine = IO.get_tm(args[0])

  # Override start state
  start_state = ord(options.start_state) - ord("A")
  assert 0 <= start_state < machine.num_states, start_state
  machine.init_state = Turing_Machine.Simple_Machine_State(start_state)

  if not options.quiet:
    if machine.num_states <= 10 and machine.num_symbols <= 10:
      print()
      print(TM_Print.tm_to_markdown(machine))
    print(machine.ttable_str())
    print()

  run(
    machine,
    options.block_size,
    options.backsymbol,
    options,
  )
