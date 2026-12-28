#! /usr/bin/env python3
#
# test_Enumerate.py
#
"""
Unit test for "Enumerate.py".
"""

import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import Enumerate
import IO
import Macro_Simulator
import TM_Enum
import Work_Queue
from IO.TM_Record import TM_Record

regold = False


class GoldTest(unittest.TestCase):
  # Test that Enumerator produces consistent results.
  # Note
  def setUp(self):
    # Get busy-beaver root directory.
    test_dir = os.path.dirname(__file__)
    self.root_dir = os.path.join(test_dir, os.pardir)
    self.root_dir = os.path.normpath(self.root_dir)

  def test_goldfiles(self):
    # Clear out test directory to start fresh.
    test_dir = tempfile.mkdtemp()
    test_dir_source = os.path.dirname(__file__)
    for states, symbols in [(2, 2), (2, 3), (3, 2)]:
      outfile_pb = os.path.join(test_dir, "out.pb")
      outfile_txt = os.path.join(test_dir, "out.txt")
      goldfile = os.path.join(self.root_dir, "Testdata/Enum.%d.%d.out.gold" % (states, symbols))
      stderr_buf = io.StringIO()
      with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(stderr_buf):
        Enumerate.main(
          [
            "--states=%d" % states,
            "--symbols=%d" % symbols,
            "--outfile=%s" % outfile_pb,
            # Makes tests deterministic
            "--max-loops=10_000",
            "--time=0",
            "--force",
          ]
        )
      self.assertEqual(stderr_buf.getvalue(), "")
      # For now, use old style text so that we have extra info.
      subprocess.call(
        [
          "python3",
          os.path.join(test_dir_source, "IO_Convert.py"),
          outfile_pb,
          outfile_txt,
          "--outformat=text_old",
        ],
        stdout=subprocess.DEVNULL,
      )
      if regold:
        subprocess.call(["mv", outfile_txt, goldfile])
      else:
        proc = subprocess.run(["diff", goldfile, outfile_txt])
        self.assertEqual(0, proc.returncode)
    # Clean up after ourselves.
    shutil.rmtree(test_dir)

  def test_exception_clears_status_and_preserves_ttable(self):
    ttable = "1RB1RG_1LC0LF_0RE1LD_0LB1LC_1RE1RA_0LE0LB_1RZ1LF"
    tm_record = TM_Record(tm_enum=TM_Enum.TM_Enum(IO.parse_tm(ttable), allow_no_halt=False))
    options = Enumerate.get_options_parser().parse_args(
      ["--states=7", "--symbols=2", "--outfile=/dev/null", "--force"]
    )[0]
    enumerator = Enumerate.Enumerator(
      options,
      writer=mock.MagicMock(),
      stack=mock.MagicMock(spec=Work_Queue.Work_Queue),
      pout=None,
    )

    def failing_run(record, _options, _time_limit):
      record.proto.status.halt_status.is_decided = True
      record.proto.status.halt_status.is_halting = True
      raise RuntimeError("boom")

    stderr_buf = io.StringIO()
    with (
      mock.patch.object(Macro_Simulator, "run_options", side_effect=failing_run),
      contextlib.redirect_stderr(stderr_buf),
    ):
      enumerator.run(tm_record)

    self.assertIn("ERROR: Exception raised while simulating TM:", stderr_buf.getvalue())
    self.assertIn("RuntimeError: boom", stderr_buf.getvalue())

    self.assertTrue(tm_record.proto.filter.simulator.result.unknown_info.threw_exception)
    self.assertFalse(tm_record.proto.status.halt_status.is_decided)
    self.assertFalse(tm_record.proto.status.halt_status.is_halting)

    enumerator.add_result(tm_record)
    self.assertEqual(enumerator.num_unknown, 1)
    self.assertEqual(enumerator.num_halt, 0)
    self.assertEqual(tm_record.ttable_str(), ttable)

  def test_invalid_infile_prints_friendly_error_without_traceback(self):
    bad_line = (
      "1    1RB---_1LC0RE_1LD0LC_1RB1LF_1RB0RG_1LC1LA_0LD1RB"
      "    steps=256803066709652198164657135976    nonzeros=290879086092468"
    )
    with tempfile.TemporaryDirectory() as tmpdir:
      infile = os.path.join(tmpdir, "halters_exact_steps.txt")
      outfile = os.path.join(tmpdir, "out.pb")
      with open(infile, "w") as f:
        f.write(bad_line + "\n")

      proc = subprocess.run(
        [
          sys.executable,
          os.path.join(os.path.dirname(__file__), "Enumerate.py"),
          "--infile",
          infile,
          "--outfile",
          outfile,
        ],
        capture_output=True,
        text=True,
      )

      self.assertEqual(proc.returncode, 1)
      self.assertNotIn("Traceback", proc.stderr)
      self.assertIn("line 1", proc.stderr)
      self.assertIn(bad_line, proc.stderr)
      self.assertIn("Standard TM text format", proc.stderr)


if __name__ == "__main__":
  if "--regold" in sys.argv:
    regold = True
    sys.argv.remove("--regold")
  unittest.main()
