"""Seal public Actions artifacts for the study operator and the isolated prediction consumer."""
import argparse
import io
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile


ROOT = Path(__file__).resolve().parents[1]
CERTS = ROOT / "experiments/archive-recipients"
KEYS = ROOT / "artifacts/decision-study/keys"
MEMBER = "evidence.cms"
NAMES = {"evaluation", "inference-evidence", "prediction"}


def openssl(*args, data=None):
    binary = shutil.which("openssl")
    if not binary and os.name == "nt" and shutil.which("git"):
        binary = Path(shutil.which("git")).resolve().parents[1]/"usr/bin/openssl.exe"
    if not binary or not Path(binary).is_file():
        raise RuntimeError("OpenSSL is required")
    return subprocess.run([str(binary),*map(str,args)],input=data,check=True,
                          capture_output=True,timeout=90).stdout


def generate_keys():
    """Operator-only. Existing key pairs are checked and never regenerated."""
    KEYS.mkdir(parents=True,exist_ok=True)
    CERTS.mkdir(parents=True,exist_ok=True)
    role = "archive"
    key,cert = KEYS/(role+".key"),CERTS/(role+".pem")
    if cert.exists() and not key.exists():
        raise FileNotFoundError(f"The archive certificate is already registered. Reading its sealed artifacts requires the matching operator key at {key}.")
    if key.exists() and not cert.exists():
        raise FileNotFoundError(f"Restore the registered public certificate at {cert} for the existing archive key.")
    if not key.exists() and not cert.exists():
        with TemporaryDirectory(dir=KEYS) as tmp:
            k,c = Path(tmp)/"key",Path(tmp)/"cert"
            openssl("req","-x509","-newkey","rsa:3072","-nodes","-days","3650","-sha256",
                    "-subj","/CN=PatchLedger "+role,"-keyout",k,"-out",c)
            os.chmod(k,0o600)
            os.link(k,key)
            cert.write_bytes(c.read_bytes())
    if (openssl("pkey","-in",key,"-pubout").strip()!=
            openssl("x509","-in",cert,"-pubkey","-noout").strip()):
        raise ValueError("Certificate and private key differ")


def seal(name, source, target, *, formal=False):
    if name not in NAMES or not source.is_dir():
        raise ValueError("Unexpected artifact")
    files = sorted(source.rglob("*"))
    if any(f.is_symlink() for f in files):
        raise ValueError("Refusing symlinks in evidence")
    files = [f for f in files if f.is_file()]
    prediction_names = {f.relative_to(source).as_posix() for f in files}
    allowed = [{"prediction.jsonl"}]
    if formal:
        allowed.append({"prediction.jsonl","fallback/prediction.jsonl"})
    if not files or (name=="prediction" and prediction_names not in allowed):
        raise ValueError("Incomplete artifact")
    role = "archive"
    target.mkdir(exist_ok=False,parents=True)
    with TemporaryDirectory() as tmp:
        archive = Path(tmp)/"evidence.zip"
        with ZipFile(archive,"x",compression=ZIP_DEFLATED,compresslevel=4) as z:
            for f in files:
                z.write(f,f.relative_to(source).as_posix())
        openssl("cms","-encrypt","-binary","-aes-256-gcm","-outform","DER","-in",archive,
                "-out",target/MEMBER,"-recip",CERTS/(role+".pem"),"-keyopt","rsa_padding_mode:oaep",
                "-keyopt","rsa_oaep_md:sha256")


def decrypt(data, key):
    clear = openssl("cms","-decrypt","-binary","-inform","DER","-inkey",key,data=data)
    with ZipFile(io.BytesIO(clear)) as archive:
        if not archive.namelist() or archive.testzip() is not None:
            raise ValueError("Invalid decrypted archive")
    return clear


def local_archive(envelope, name):
    with ZipFile(envelope) as outer:
        if name not in NAMES or outer.namelist()!=[MEMBER]:
            raise ValueError("Unexpected public artifact payload")
        role = "archive"
        return decrypt(outer.read(MEMBER),KEYS/(role+".key"))


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="operation",required=True)
    sub.add_parser("init")
    command = sub.add_parser("seal")
    command.add_argument("name",choices=sorted(NAMES))
    command.add_argument("source",type=Path)
    command.add_argument("target",type=Path)
    command.add_argument("--formal",action="store_true")
    args = cli.parse_args()
    if args.operation=="init":
        generate_keys()
    else:
        seal(args.name,args.source,args.target,formal=args.formal)



if __name__=="__main__":
    main()
