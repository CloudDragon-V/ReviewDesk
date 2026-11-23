import csv
import io
import json
import unittest
from zipfile import ZipFile

from bench import BASE, cases, coverage, projects, verify
from trials import RUBRIC


class FrozenStudyTests(unittest.TestCase):
    def test_frozen_sources_and_gold(self):
        verify()
        files=projects()
        dev,hold=cases("development"),cases("holdout")
        self.assertEqual((len(dev),len(hold)),(10,20))
        self.assertFalse({c["project"] for c in dev}&{c["project"] for c in hold})
        for case in dev+hold:
            for loc in case["required"]:
                lines=files[case["project"]][loc["path"]].splitlines()
                self.assertTrue(1<=loc["start_line"]<=loc["end_line"]<=len(lines))

    def test_all_coverage_needs_every_line_after_clipping(self):
        def span(lo,hi):
            return {"path":"example.py","start_line":lo,"end_line":hi}
        self.assertTrue(coverage([span(1,2),span(3,8)],[span(2,4)]))
        self.assertFalse(coverage([span(1,2),span(4,8)],[span(2,4)]))

    def test_distribution_packages(self):
        directory=BASE/"发放材料"
        if not directory.exists():
            self.skipTest("可转发的材料独立交付，源码包中可不附成品")
        with ZipFile(directory/"同学试用包.zip") as archive:
            self.assertEqual(len(archive.namelist()),9)
            participants=[]
            for i in range(1,7):
                text=archive.read(f"P{i}.html").decode()
                tasks=json.loads(text.split("const tasks=",1)[1].split(", answers=[];",1)[0])
                self.assertEqual(len({task["opinion"] for task in tasks}),8)
                self.assertEqual(sum(bool(task["related"]) for task in tasks),4)
                self.assertTrue(all(set(task)=={"code","opinion","files","primary","related"} for task in tasks))
                participants.append({task["opinion"]:task for task in tasks})
            for name in participants[0]:
                sample=[p[name] for p in participants]
                self.assertEqual(sum(bool(task["related"]) for task in sample),3)
                self.assertTrue(all(t["primary"]==sample[0]["primary"] and t["files"]==sample[0]["files"] for t in sample))
        with ZipFile(directory/"独立评分包.zip") as archive:
            orders=[]
            for label in "AB":
                source=archive.read(f"answer-rater-{label}.csv").decode("utf-8-sig")
                rows=list(csv.DictReader(io.StringIO(source)))
                self.assertEqual(len(rows),120)
                self.assertTrue(all(set(RUBRIC)<=r.keys() and "mode" not in r and "case" not in r for r in rows))
                self.assertTrue(all(not r["correctness_0_1_2"] and not r["evidence_0_1_2"] for r in rows))
                orders.append([r["blind_id"] for r in rows])
            self.assertNotEqual(*orders)
            self.assertEqual(set(orders[0]),set(orders[1]))
            self.assertFalse(any("sealed" in n or "mapping" in n for n in archive.namelist()))


if __name__=="__main__":
    unittest.main()
