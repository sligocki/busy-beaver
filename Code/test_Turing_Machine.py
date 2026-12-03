#! /usr/bin/env python3
"""
Unit test for "Macro/Turing_Machine.py"
"""

import os
import unittest

import IO
from Macro import Turing_Machine


class SystemTest(unittest.TestCase):
  def setUp(self):
    # Get busy-beaver root directory.
    test_dir = os.path.dirname(__file__)
    self.root_dir = os.path.join(test_dir, os.pardir)
    self.root_dir = os.path.normpath(self.root_dir)

  def load_tm(self, name):
    filename = os.path.join(self.root_dir, "Machines", name)
    return IO.load_tm(filename, 0)

  def test_block_repeat(self):
    """Test that Block_Macro_Machine can detect repeats efficiently even for giant block sizes."""
    tm = IO.parse_tm("0RA1LA")
    block_size = 100
    macro_machine = Turing_Machine.Block_Macro_Machine(tm, block_size)
    macro_symbol = Turing_Machine.Block_Symbol((0, 1) + (0,) * (block_size - 2))

    trans = macro_machine.get_trans_object(macro_symbol, macro_machine.init_state, Turing_Machine.RIGHT)

    self.assertEqual(trans.condition, Turing_Machine.INF_REPEAT)

  def test_backsymbol_repeat(self):
    """Test that Backsymbol_Macro_Machine can detect repeats efficiently even for giant block sizes."""
    tm = IO.parse_tm("0RA1LA")
    block_size = 100
    block_m = Turing_Machine.Block_Macro_Machine(tm, block_size)
    macro_machine = Turing_Machine.Backsymbol_Macro_Machine(block_m)

    back_symbol = Turing_Machine.Block_Symbol((0,) * block_size)
    front_symbol = Turing_Machine.Block_Symbol((1,) * block_size)
    state = Turing_Machine.Backsymbol_Macro_Machine_State(tm.init_state, back_symbol)

    trans = macro_machine.get_trans_object(front_symbol, state, Turing_Machine.RIGHT)

    self.assertEqual(trans.condition, Turing_Machine.INF_REPEAT)

  def test_machine_ttable_to_str(self):
    self.assertEqual(
      Turing_Machine.machine_ttable_to_str(self.load_tm("2x2-6-4")),
      """
Transition table:

       +-----+-----+
       |  0  |  1  |
   +---+-----+-----+
   | A | 1RB | 1LB |
   +---+-----+-----+
   | B | 1LA | 1RZ |
   +---+-----+-----+

""",
    )

    # Test machine with >2 states and symbols
    self.assertEqual(
      Turing_Machine.machine_ttable_to_str(self.load_tm("3x3-e17")),
      """
Transition table:

       +-----+-----+-----+
       |  0  |  1  |  2  |
   +---+-----+-----+-----+
   | A | 1RB | 2LA | 1LC |
   +---+-----+-----+-----+
   | B | 0LA | 2RB | 1LB |
   +---+-----+-----+-----+
   | C | 1RZ | 1RA | 1RC |
   +---+-----+-----+-----+

""",
    )

    # Test machine with Unused transition (---)
    self.assertEqual(
      Turing_Machine.machine_ttable_to_str(self.load_tm("Lafitte.Papazian.complex")),
      """
Transition table:

       +-----+-----+-----+-----+
       |  0  |  1  |  2  |  3  |
   +---+-----+-----+-----+-----+
   | A | 1RB | 2RA | 2LA | 1LA |
   +---+-----+-----+-----+-----+
   | B | 2LA | 3RB | --- | 0RA |
   +---+-----+-----+-----+-----+

""",
    )

  def test_state_str_conversions(self):
    self.assertEqual(Turing_Machine.state_to_str(0), "A")
    self.assertEqual(Turing_Machine.state_to_str(25), "Z")
    self.assertEqual(Turing_Machine.state_to_str(26), "AA")
    self.assertEqual(Turing_Machine.state_to_str(27), "AB")
    self.assertEqual(Turing_Machine.state_to_str(51), "AZ")
    self.assertEqual(Turing_Machine.state_to_str(52), "BA")
    self.assertEqual(Turing_Machine.state_to_str(701), "ZZ")
    self.assertEqual(Turing_Machine.state_to_str(702), "AAA")

    for i in range(2000):
      s = Turing_Machine.state_to_str(i)
      self.assertEqual(Turing_Machine.str_to_state(s), i)

  def test_halt_state_str(self):
    self.assertEqual(Turing_Machine.halt_state_str(2), "Z")
    self.assertEqual(Turing_Machine.halt_state_str(25), "Z")
    self.assertEqual(Turing_Machine.halt_state_str(26), "ZZ")
    self.assertEqual(Turing_Machine.halt_state_str(701), "ZZ")
    self.assertEqual(Turing_Machine.halt_state_str(702), "ZZZ")

  def test_tape_span(self):
    from Macro import Tape

    tm = IO.parse_tm("1RB1LB_1LA1RZ")
    b_tm = Turing_Machine.Block_Macro_Machine(tm, 2)
    bs_tm = Turing_Machine.Backsymbol_Macro_Machine(b_tm)

    # Empty tape
    t = Tape.Chain_Tape()
    t.init(b_tm.init_symbol, 0, None)
    self.assertEqual(t.get_span(b_tm, None), 0)

    # TODO: Update these spans to correct values once we implement that code
    # Single block, single nonzero: 01^1 (span 1)
    t.tape[0].append(Tape.Repeated_Symbol(Turing_Machine.Block_Symbol((0, 1)), 1))
    self.assertEqual(t.get_span(b_tm, None), 2)

    # Single block, multiple repetitions: 01^3 (span 5: 1 0 1 0 1)
    t = Tape.Chain_Tape()
    t.init(b_tm.init_symbol, 0, None)
    t.tape[0].append(Tape.Repeated_Symbol(Turing_Machine.Block_Symbol((0, 1)), 3))
    self.assertEqual(t.get_span(b_tm, None), 6)

    # Multiple blocks with intermediate zeros: 01^1 00^10 10^1 (span 1 + 20 + 1 = 22)
    t = Tape.Chain_Tape()
    t.init(b_tm.init_symbol, 0, None)
    t.tape[0].append(Tape.Repeated_Symbol(Turing_Machine.Block_Symbol((0, 1)), 1))
    t.tape[0].append(Tape.Repeated_Symbol(Turing_Machine.Block_Symbol((0, 0)), 10))
    t.tape[1].append(Tape.Repeated_Symbol(Turing_Machine.Block_Symbol((1, 0)), 1))
    self.assertEqual(t.get_span(b_tm, None), 24)

    # Backsymbol non-zero
    state = Turing_Machine.Backsymbol_Macro_Machine_State(tm.init_state, Turing_Machine.Block_Symbol((1, 1)))
    t = Tape.Chain_Tape()
    t.init(b_tm.init_symbol, 0, None)
    self.assertEqual(t.get_span(bs_tm, state), 2)

    # Block size 3 with both leading and trailing zeros: (0, 1, 0)^2 (span 4: 1 0 1)
    b3_tm = Turing_Machine.Block_Macro_Machine(tm, 3)
    t = Tape.Chain_Tape()
    t.init(b3_tm.init_symbol, 0, None)
    t.tape[0].append(Tape.Repeated_Symbol(Turing_Machine.Block_Symbol((0, 1, 0)), 2))
    self.assertEqual(t.get_span(b3_tm, None), 6)

  def test_block_timeout(self):
    """Test that Block_Macro_Machine handles an expired TimeLimit without IndexError."""
    tm = IO.parse_tm("1RB0LG_0RC1RA_1LD0LF_1LE---_1RE1LC_0LG0LC_0RA0RG")
    tm.time_limit.expire()
    b_tm = Turing_Machine.Block_Macro_Machine(tm, 2)

    trans = b_tm.get_trans_object(b_tm.init_symbol, b_tm.init_state, b_tm.init_dir)
    self.assertEqual(trans.condition, Turing_Machine.TIME_OUT)
    self.assertEqual(trans.condition_details, (0,))

  def test_backsymbol_block_timeout_race(self):
    """Test timeout firing inside Backsymbol_Macro_Machine before Block_Macro_Machine.get_trans_object."""
    from optparse import OptionParser

    import Macro_Simulator
    from Macro import Simulator

    tm = IO.parse_tm("1RB0LG_0RC1RA_1LD0LF_1LE---_1RE1LC_0LG0LC_0RA0RG")
    b_tm = Turing_Machine.Block_Macro_Machine(tm, 2)
    bs_tm = Turing_Machine.Backsymbol_Macro_Machine(b_tm)

    orig_get_trans = b_tm.get_trans_object

    def expire_and_get_trans(*args, **kwargs):
      tm.time_limit.expire()
      return orig_get_trans(*args, **kwargs)

    b_tm.get_trans_object = expire_and_get_trans

    parser = OptionParser()
    Macro_Simulator.add_option_group(parser)
    options, _ = parser.parse_args([])
    options.time = 0
    sim = Simulator.Simulator(bs_tm, options)
    sim.step()
    self.assertEqual(sim.op_state, Turing_Machine.TIME_OUT)


if __name__ == "__main__":
  unittest.main()
