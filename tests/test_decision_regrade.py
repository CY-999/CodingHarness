import base64
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import pyarrow as pa
import pyarrow.parquet as pq
import yaml


ROOT = Path(__file__).resolve().parents[1]


class DecisionRegrade(unittest.TestCase):
    def test_only_the_handoff_can_access_the_original_prediction(self):
        workflow=yaml.safe_load((ROOT/".github/workflows/decision-regrade.yml").read_bytes())
        self.assertEqual(set(workflow.get(True,workflow.get("on"))),{"workflow_dispatch"})
        self.assertEqual(workflow["permissions"],{"contents":"read"})
        job=workflow["jobs"]["evaluation"]
        self.assertEqual(job["timeout-minutes"],8)
        steps=job["steps"]
        handoff,=[s for s in steps if "secrets." in json.dumps(s)]
        self.assertEqual(handoff["env"],{"ORIGINAL_JSONL_B64":"${{ secrets.CH_SCORE_46823398036 }}"})
        self.assertNotIn("DEEPSEEK",json.dumps(workflow))
        self.assertIn("env -i",next(s["run"] for s in steps if s.get("id")=="grade"))
        script=handoff["run"].split("python -I - <<'PY'\n",1)[1].split("\nPY",1)[0]
        def transfer(raw, directory):
            env={**os.environ,"RUNNER_TEMP":directory,"ORIGINAL_JSONL_B64":base64.b64encode(raw).decode()}
            return subprocess.run([sys.executable,"-I","-"],input=script,text=True,env=env,capture_output=True)
        with TemporaryDirectory() as tmp:
            # Same encoded size as the registered submission, different content.
            result=transfer(b"X"*1069,tmp)
            self.assertNotEqual(result.returncode,0)
            self.assertIn("checksum mismatch",result.stderr)
            output=Path(tmp)/"original"
            self.assertFalse(output.exists())
            # The original artifact is available only in the operator's private local archive.
            archive=ROOT/"artifacts/decision-study/46823398036/prediction.zip"
            if archive.is_file():
                with ZipFile(archive) as z:
                    raw=z.read("prediction.jsonl")
                self.assertEqual(transfer(raw,tmp).returncode,0)
                self.assertEqual((output/"prediction.jsonl").read_bytes(),raw)
                proof=json.loads((output/"regrade-audit.json").read_bytes())
                self.assertEqual(proof["source_run"],46823398036)
                self.assertEqual(proof["prediction_jsonl_sha256"],hashlib.sha256(raw).hexdigest())
                self.assertEqual(proof["prediction_sha256"],hashlib.sha256(json.loads(raw)["model_patch"].encode()).hexdigest())

    def test_official_dataset_projection_matches_filtered_parquet_and_closes_stream(self):
        shell=(ROOT/"scripts/evaluate.sh").read_text()
        reader=shell.split('python - "$instance_file" "$prediction" <<\'PY\'\n',1)[1].split("\nPY\n",1)[0]
        fields={"image":"image:latest","eval_script":"synthetic-test","repo":"org/pkg","version":"1",
                "FAIL_TO_PASS":["t1"],"PASS_TO_PASS":[],"log_parser":"parser","eval_type":"test",
                "patch":"synthetic-gold","excluded":"irrelevant"}
        target="fixture__project-2"
        rows=[dict(fields,instance_id=i) for i in ("unused-1","unused-2",target,"unused-3")]
        buf=BytesIO()
        pq.write_table(pa.Table.from_pylist(rows),buf,row_group_size=2)
        source=BytesIO(buf.getvalue())
        def make_spec(row):
            return SimpleNamespace(**row)
        def open_frozen(path,mode):
            self.assertEqual(path,"datasets/SWE-bench/SWE-bench_Lite@frozen/data/test-00000-of-00001.parquet")
            return source
        hub=SimpleNamespace(HfFileSystem=lambda *,token:SimpleNamespace(open=open_frozen))
        stubs={"huggingface_hub":hub,"swebench.harness.utils":SimpleNamespace(make_test_spec=make_spec)}
        def checked_read(original,group,**kwargs):
            self.assertIs(kwargs["use_threads"],False)
            if group==0:
                self.assertEqual(kwargs["columns"],["instance_id"])
            return direct(original,group,**kwargs)
        direct=pq.ParquetFile.read_row_group
        with TemporaryDirectory() as tmp:
            out=Path(tmp)/"instance.json"
            prediction=Path(tmp)/"prediction.jsonl"
            prediction.write_text(json.dumps({"instance_id":target,"model_name_or_path":"fixture","model_patch":"test"}))
            columns=[key for key in rows[0] if key not in ("patch","excluded")]
            expected=pq.read_table(BytesIO(buf.getvalue()),columns=columns,filters=[("instance_id","=",target)]).to_pylist()
            with (patch.dict(sys.modules,stubs),patch.object(pq.ParquetFile,"read_row_group",checked_read),
                  patch.dict(os.environ,{"INSTANCE":target,"IMAGE":"image","DATA_REV":"frozen"}),
                  patch.object(sys,"argv",["-",str(out),str(prediction)])):
                exec(compile(reader,"frozen-dataset-reader","exec"),{})
            self.assertEqual(json.loads(out.read_bytes()),expected)
            self.assertTrue(source.closed)
