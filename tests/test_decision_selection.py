from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from scripts import official_evaluation, select_adaptive_tasks as adaptive, select_context_tasks as original, study_tasks


def digest(ids):
    return sha256("\n".join(sorted(ids)).encode()).hexdigest()


class DecisionSelection(unittest.TestCase):
    def test_official_container_uses_only_a_registered_offline_wheelhouse(self):
        container=Mock()
        creates=[]
        class Collection:
            def create(self,image,**options):
                creates.append(options)
                return container
        class Container:
            def start(self):
                pass
        def request_container(*args, **kwargs):
            return Collection().create("fixture:latest", name="fixture")
        with TemporaryDirectory() as tmp:
            (Path(tmp)/"example-0-py3-none-any.whl").write_bytes(b"synthetic transport fixture")
            fake_sdk=SimpleNamespace(ContainerCollection=Collection,Container=Container)
            env={"EVAL_WHEELHOUSE":tmp,"CONTEXT_STUDY":"true","IMAGE":"fixture","INSTANCE":"fixture-1"}
            with (patch.dict(sys.modules,{"docker.models.containers":fake_sdk}),
                  patch.dict(os.environ,env,clear=True),
                  patch.object(official_evaluation.runpy,"run_module",side_effect=request_container),
                  patch.object(official_evaluation,"lookup") as lookup):
                lookup.return_value={"wheel_lock":"requirements/pylint-build.txt"}
                official_evaluation.main()
                lookup.assert_called_once_with("fixture-1",study=True,evaluation_metadata=True)
                self.assertEqual(creates[0]["network_mode"],"none")
                self.assertEqual(creates[0]["environment"],{"PIP_NO_INDEX":"1","PIP_FIND_LINKS":"/tmp/codingharness-wheels"})
                self.assertEqual(container.put_archive.call_count,1)
                lookup.return_value={"wheel_lock":None}
                with self.assertRaisesRegex(ValueError,"wheelhouse"):
                    official_evaluation.main()
                self.assertEqual(len(creates),1)

    def test_scoring_only_build_metadata_preserves_historical_lookups(self):
        def task(instance):
            return {"instance_id":instance,"repo":"group/project","role":"development","base_commit":"a"*40,
                    "image":"swebench/sweb.eval.x86_64.fixture","image_digest":"sha256:"+"b"*64,
                    "problem_statement":"synthetic"}
        def manifest(*tasks):
            return dict(tasks=list(tasks),revision=study_tasks.REVISION,split="test")
        with TemporaryDirectory() as tmp, patch.object(study_tasks,"ROOT",Path(tmp)):
            directory=Path(tmp)/"experiments"
            directory.mkdir()
            old="django__django-16379"
            new="group__project-123"
            (directory/"tasks.json").write_text(json.dumps(manifest(task(old))))
            self.assertNotIn("wheel_lock",study_tasks.lookup(old,study=True))
            self.assertEqual(study_tasks.lookup(old,evaluation_metadata=True)["wheel_lock"],"requirements/pytest-build.txt")
            data=manifest(task(new))
            for build, expected in [
                ({"pyproject":True,"wheel_lock":"requirements/pylint-build.txt"},"requirements/pylint-build.txt"),
                ({"pyproject":False,"setup_py":True,"wheel_lock":None},None),
                ({"pyproject":True,"wheel_lock":"../other.txt"},"reject"),
                ({"pyproject":True,"wheel_lock":None},"reject"),
            ]:
                data["selection"]={"public_build_metadata":{new:build}}
                (directory/"decision-tasks.json").write_text(json.dumps(data))
                with self.assertRaises(ValueError):
                    study_tasks.lookup(new)
                self.assertNotIn("wheel_lock",study_tasks.lookup(new,study=True))
                if expected=="reject":
                    with self.assertRaises(ValueError):
                        study_tasks.lookup(new,study=True,evaluation_metadata=True)
                else:
                    self.assertEqual(study_tasks.lookup(new,study=True,evaluation_metadata=True)["wheel_lock"],expected)

    def test_legacy_ranking_and_all_prior_development_ids_excluded(self):
        # All rows are synthetic. Neither the network nor real manifests are consulted.
        repos = [f"group/project{n}" for n in range(8)]
        snapshot = {"dataset":"fixture","split":"test","revision":"synthetic"}
        base = dict(snapshot, tasks=[])
        sealed = [f"sealed-{n}" for n in range(60)]
        previous = dict(snapshot, tasks=[{"repo":r,"instance_id":r+"-old"} for r in repos],
                        selection={"reserved_holdout_sha256":digest(sealed)})
        rows = [{"repo":r,"instance_id":f"{r}-{n}","problem_statement":"synthetic fit error"}
                for r in repos for n in range(6)]
        def expected(seed, excluded=()):
            rank = lambda tag,i: sha256(f"{seed}/{tag}/{i}".encode()).digest()
            chosen = []
            for r in sorted(repos,key=lambda r:rank("repo",r))[:6]:
                pool = [row["instance_id"] for row in rows if row["repo"]==r and row["instance_id"] not in excluded]
                chosen.append(min(pool,key=lambda i:rank("case",i)))
            return chosen

        with (patch.object(adaptive,"HOLDOUT_DIGEST",digest(sealed)),
              patch.object(original,"read_inputs",return_value=(sealed, rows)) as reader,
              patch.object(original,"image_for",side_effect=lambda row:dict(row)),
              patch.object(adaptive,"build_metadata",return_value={"fixture":True})):
            default = adaptive.select(base,previous)
            self.assertEqual([x["instance_id"] for x in default["tasks"]],expected(20261202))
            self.assertEqual(set(default["selection"]),{"seed","reserved_holdout_size","reserved_holdout_sha256",
                                                       "max_compressed_bytes","public_build_metadata"})
            selected = expected(20261203)
            manifests = [dict(snapshot,tasks=[{"instance_id":i} for i in group]) for group in (selected[:3],selected[3:])]
            new = adaptive.select(base,previous,seed=20261203,exclude_manifests=iter(manifests))
            self.assertEqual([x["instance_id"] for x in new["tasks"]],expected(20261203,selected))
            self.assertEqual(new["selection"]["additional_excluded_sha256"],digest(selected))
            self.assertEqual(new["selection"]["additional_excluded_count"],6)
            self.assertEqual(reader.call_args.kwargs["expected_holdout_sha256"],digest(sealed))
            self.assertTrue(set(selected)<=reader.call_args.kwargs["excluded_ids"])
            reader.reset_mock()
            with self.assertRaisesRegex(ValueError,"Different original data snapshots"):
                adaptive.select(base,previous,exclude_manifests=[dict(manifests[0],revision="other")])
            reader.assert_not_called()

    def test_text_projection_fails_closed_and_filters_ids_before_read(self):
        ids = [f"fixture-{i:03}" for i in range(300)]
        base = {"dataset":"fixture","revision":"synthetic","tasks":[]}
        ranked = sorted(ids,key=lambda i:original.rank("holdout",i))
        filesystem = Mock()
        filesystem.open.side_effect = lambda *args: BytesIO()
        id_table = Mock()
        id_table.column.return_value.to_pylist.return_value = ids
        text_table = Mock()
        text_table.to_pylist.return_value = []
        with (patch.object(original,"HfFileSystem",return_value=filesystem),
              patch.object(original.pq,"read_table",side_effect=[id_table,id_table,text_table]) as read):
            with self.assertRaisesRegex(ValueError,"registered holdout differs"):
                original.read_inputs(base,expected_holdout_sha256="wrong")
            self.assertEqual(read.call_count,1)
            self.assertEqual(read.call_args.kwargs["columns"],["instance_id"])
            excluded = ranked[60:68]
            holdout,_ = original.read_inputs(base,expected_holdout_sha256=digest(ranked[:60]),excluded_ids=excluded)
            self.assertEqual(holdout,ranked[:60])
            self.assertEqual(read.call_args.kwargs["filters"],[("instance_id","in",ranked[68:])])
            self.assertEqual(set(read.call_args.kwargs["columns"]),
                             {"repo","instance_id","base_commit","problem_statement","image"})
