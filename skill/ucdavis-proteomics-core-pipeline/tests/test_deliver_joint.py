#!/usr/bin/env python3
"""`core_submission.py deliver` for a JOINT session: one that names several submissions
(session.py init --submission, the first the main one) and was made BEFORE they were staged, so
it is not under the main submission's work dir and its raw files are more than the main
submission's staged files. Pinned here:
  * every named submission staged, every raw file in the union of their stage records ->
    deliver passes without --force, and says what it checked;
  * a named submission with no stage record -> refused, naming it;
  * a raw file that no named submission's stage record has -> refused, naming it;
  * a session that names only this submission is judged as before (foreign files refused).
Synthetic data only (PROT_0807 and PROT_9001), no network.
"""
import json
import os
import shutil
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
sys.path.insert(0, SCRIPTS)
sys.path.insert(0, HERE)

import test_core_submission as tcs             # noqa: E402

write, read, run = tcs.write, tcs.read, tcs.run
OTHER_HEX = "bb1122334455"


class DeliverJoint(tcs.DeliverBase):
    def stage_other(self):
        """Stage PROT_9001 (two runs of its own); returns its raw files."""
        summary, _ = tcs.write_summary(self.tmp, tcs.record(internal_id="PROT_9001", sid=OTHER_HEX),
                                       name="other_summary.json")
        raws = [tcs.tims(self.tmp, "03132025", u, i) for i, u in enumerate(("QB1", "QB2"), 5)]
        flist = write(self.tmp, "other_files.txt", "\n".join(raws) + "\n")
        rc, st, p = run(["stage", "--summary", summary, "--files", flist, "--apply"], self.env)
        self.assertEqual(rc, 0, p.stdout + p.stderr)
        return raws

    def joint_session(self, raws, names=("PROT_0807", "PROT_9001")):
        """A copy of the finished session outside the work dir, naming `names`, searching `raws`."""
        other = os.path.join(self.tmp, "group", "sessions", "joint")
        shutil.copytree(self.session, other, symlinks=True)
        write(other, "input/raw_files.txt", "# Raw MS files\n" + "\n".join(raws) + "\n")
        write(other, "logs/qc_bracket.json", json.dumps(tcs.qc_record("good", session=other)))
        write(other, "session.json", json.dumps({"analysis_for": {"submissions": list(names)}}))
        return other

    def deliver_from(self, session, *extra):
        return run(["deliver", "--summary", self.summary, "--session", session, "--label", "t1",
                    "--include-raw", "no"] + list(extra), self.env)

    def test_a_joint_session_made_before_staging_is_delivered_without_force(self):
        other_raws = self.stage_other()
        ses = self.joint_session(self.raw_files + other_raws)
        rc, out, p = self.deliver_from(ses, "--apply")
        self.assertEqual(rc, 0, p.stdout + p.stderr)
        why = out["session_ownership"]
        self.assertIn("joint session", why)
        self.assertIn("PROT_0807: 2 of 2 staged", why)
        self.assertIn("PROT_9001: 2 of 2 staged", why)
        dj = json.loads(read(os.path.join(ses, "delivery.json")))
        self.assertEqual(dj["session_ownership"], why)

    def test_a_named_submission_that_is_not_staged_is_refused_by_name(self):
        ses = self.joint_session(self.raw_files + [tcs.tims(self.tmp, "03132025", "QB1", 5)])
        rc, out, p = self.deliver_from(ses)
        self.assertEqual(rc, 2, p.stdout + p.stderr)
        self.assertIn("PROT_9001", out["error"])
        self.assertIn("no usable stage record", out["error"])

    def test_a_raw_file_in_no_stage_record_is_refused(self):
        other_raws = self.stage_other()
        stray = tcs.tims(self.tmp, "03142025", "ZZ9", 9)
        ses = self.joint_session(self.raw_files + other_raws + [stray])
        rc, out, p = self.deliver_from(ses)
        self.assertEqual(rc, 2, p.stdout + p.stderr)
        self.assertIn("in none of their stage records", out["error"])
        self.assertIn(os.path.basename(stray), out["error"])

    def test_a_session_naming_only_this_submission_is_judged_as_before(self):
        stray = tcs.tims(self.tmp, "03142025", "ZZ9", 9)
        ses = self.joint_session(self.raw_files + [stray], names=("PROT_0807",))
        rc, out, p = self.deliver_from(ses)
        self.assertEqual(rc, 2, p.stdout + p.stderr)
        self.assertIn("is not a subset of the 2 staged", out["error"])

    def test_a_joint_session_that_does_not_name_this_submission_is_refused(self):
        other_raws = self.stage_other()
        ses = self.joint_session(self.raw_files + other_raws, names=("PROT_9001", "PROT_9002"))
        rc, out, p = self.deliver_from(ses)
        self.assertEqual(rc, 2, p.stdout + p.stderr)
        self.assertIn("does not include PROT_0807", out["error"])


if __name__ == "__main__":
    unittest.main()
