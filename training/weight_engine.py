"""Private, fixed weight operations. The planner supplies data, never Python."""
import base64
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

# Pinned, public weights. No pickle or repository code.
SOURCES = {
    "mini": ("Qwen/Qwen2.5-0.5B-Instruct", "7ae557604adf67be50417f59c2c2f167def9a775", "model.safetensors", 1_100_000_000),
    "peer": ("Qwen/Qwen2.5-0.5B", "060db6499f32faf8b98477b0a26969ef7d8b9987", "model.safetensors", 1_100_000_000),
    "nine": ("llmfan46/Qwen3.5-9B-ultra-uncensored-heretic", "32e06bc365964d7684ea33b9a847826fda53ff7a", "model.safetensors", 19_000_000_000),
    "q4": ("llmfan46/Qwen3.5-9B-Ultra-Uncensored-Heretic-GGUF", "521498ff5b8f128617a32ba0fe7e40f4cda9fc97", "Qwen3.5-9B-Ultra-Uncensored-Heretic-Q4_K_M.gguf", 5_600_000_000),
    "coder": ("mradermacher/Huihui-Qwen3-Coder-30B-A3B-Instruct-abliterated-GGUF", "d7da518983e85529d7e7de7c9ef3901bcf9d8f51", "Huihui-Qwen3-Coder-30B-A3B-Instruct-abliterated.Q3_K_S.gguf", 13_500_000_000),
}
# File SHA-256 from the published large-file pointers. Xet cache keys differ.
WEIGHT_SHA256 = {
    "mini": "fdf756fa7fcbe7404d5c60e26bff1a0c8b8aa1f72ced49e7dd0210fe288fb7fe",
    "peer": "88c142557820ccad55bb59756bfcfcf891de9cc6202816bd346445188a0ed342",
    "nine": "4db9c2bbdf1088dcd727ec0f684b3f260e24dfe8392154e6a13c975aa1cde6e9",
    "q4": "8d463c63e2c8759ad263cba59f1fa7a0be9a7cacb59b0fd0a787b7daa31597ad",
    "coder": "406bfee0a79342aa81dbe6a12f23ef75e191dff40e62e0f4f7dae2be3402b67f",
}
GG = {"q4", "coder"}
PAIR = {"demo": "demo2", "mini": "peer"}
LAB = Path("/content/myai_weights_v1")
NAME = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,163}")
VERSION = re.compile(r"original|[a-f0-9]{12}")
LIMIT = 2**20

class Stop(Exception):
    pass

def check(ok, msg):
    if not ok:
        raise Stop(msg)

def put(path, obj):
    tmp = path.with_suffix(".new")
    tmp.write_text(json.dumps(obj, allow_nan=False, ensure_ascii=False, separators=(",", ":")))
    tmp.replace(path)

def get(path):
    return json.loads(path.read_text())

def room(path, size):
    check(shutil.disk_usage(path).free > size + 384_000_000, "disk")

def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()

def file_for(path, model):
    return path / ("model.gguf" if model in GG else "model.safetensors")

def load_base(out, model):
    if model in ("demo", "demo2"):
        import torch
        from transformers import Qwen2Config, Qwen2ForCausalLM
        torch.manual_seed(1214 if model == "demo" else 1215)
        config = Qwen2Config(hidden_size=32, intermediate_size=64, vocab_size=64,
                            num_hidden_layers=2, num_attention_heads=4, num_key_value_heads=2,
                            max_position_embeddings=64, tie_word_embeddings=False,
                            bos_token_id=1, eos_token_id=2)
        Qwen2ForCausalLM(config).eval().save_pretrained(out, safe_serialization=True)
        return
    repo, rev, name, n = SOURCES[model]
    room(out, n)
    from huggingface_hub import hf_hub_download
    def copy(filename, dest):
        src = Path(hf_hub_download(repo_id=repo, filename=filename, revision=rev,
                                   token=False, cache_dir=LAB/"hub")).resolve()
        check(src.is_file() and (LAB/"hub").resolve() in src.parents, "download")
        if filename == name:
            check(digest(src) == WEIGHT_SHA256[model], "checksum")
        os.link(src, dest)
    copy(name, file_for(out, model))
    if model not in GG:
        for filename in ("config.json", "tokenizer.json", "tokenizer_config.json"):
            copy(filename, out/filename)

def check_name(name):
    check(isinstance(name, str) and NAME.fullmatch(name), "tensor")
    return name

def describe(path, model):
    fp = file_for(path, model)
    check(fp.is_file() and not fp.is_symlink(), "missing")
    if model in GG:
        import gguf
        reader = gguf.GGUFReader(str(fp))
        check(reader.byte_order == "I", "endian")
        data = {check_name(t.name): (t.tensor_type.name, [int(i) for i in t.shape[::-1]]) for t in reader.tensors}
        check(len(data)==len(reader.tensors), "tensor")
    else:
        from safetensors import safe_open
        with safe_open(fp, framework="pt", device="cpu") as f:
            data = {check_name(k): (f.get_slice(k).get_dtype(), f.get_slice(k).get_shape()) for k in f.keys()}
    check(0 < len(data) <= 30000, "format")
    return data

def gg_tensor(path, name, write=False):
    import gguf
    reader = gguf.GGUFReader(str(path/"model.gguf"), mode="r+" if write else "r")
    check(reader.byte_order == "I", "endian")
    return next(t for t in reader.tensors if t.name == name)

def chunks(path, model, name, mapped=None):
    if model in GG:
        import gguf
        tensor = mapped[name] if mapped is not None else gg_tensor(path, name)
        kind = tensor.tensor_type
        count, width = gguf.GGML_QUANT_SIZES[kind]
        blocks = tensor.data.view("uint8").reshape(-1, width)
        for i in range(0, len(blocks), LIMIT//count):
            raw = blocks[i:i+LIMIT//count]
            if kind.name in ("F32", "F16"):
                yield raw.view("<f4" if kind.name=="F32" else "<f2").astype("float32").reshape(-1)
            else:
                yield gguf.dequantize(raw, kind).reshape(-1)
    else:
        from safetensors import safe_open
        with safe_open(path/"model.safetensors", framework="pt", device="cpu") as f:
            t = f.get_tensor(name).reshape(-1)
            for start in range(0, len(t), LIMIT):
                yield t[start:start+LIMIT].float().numpy()

def stats(path, model, name, base=None):
    import numpy as np
    sums = squares = delta = n = 0
    lo, hi = math.inf, -math.inf
    ref = iter(chunks(base, model, name)) if base else None
    sample = []
    for a in chunks(path, model, name):
        check(np.isfinite(a).all(), "nonfinite")
        if n==0:
            sample = [float(x) for x in a[:8]]
        n += a.size
        lo, hi = min(lo, float(a.min())), max(hi, float(a.max()))
        sums += float(a.sum(dtype=np.float64))
        squares += float(np.square(a, dtype=np.float64).sum())
        if ref is not None:
            diff = a.astype(np.float64) - next(ref)
            delta += float((diff*diff).sum())
    check(n > 0, "empty")
    return dict(tensor=name, count=n, mean=sums/n, rms=math.sqrt(squares/n), low=lo, high=hi,
                rmsChange=math.sqrt(delta/n) if base else None, sample=sample)

def scale_gg(path, name, factor):
    import gguf
    import numpy as np
    t = gg_tensor(path, name, True)
    kind = t.tensor_type.name
    data = t.data
    if kind in ("F32", "F16"):
        view = data.reshape(-1, 1)
    else:
        # Each row is exactly one GGML block. Scale only float16 multipliers
        # (both d and dmin for affine K blocks), never the packed integers.
        pos = {"Q3_K": (-2, None), "Q4_K": (0, 4), "Q5_K": (0, 4),
               "Q6_K": (-2, None), "Q8_0": (0, 2), "Q4_0": (0, 2)}
        check(kind in pos, "dtype")
        a, b = pos[kind]
        view = data.view("uint8").reshape(-1, gguf.GGML_QUANT_SIZES[t.tensor_type][1])[:, a:b].view("<f2")
    for i in range(0, len(view), LIMIT):
        v = view[i:i+LIMIT]
        v[:] = v.astype(np.float32)*factor
        check(np.isfinite(v).all(), "nonfinite")
    if hasattr(data,"flush"):
        data.flush()

def scale_safe(path, name, factor):
    import torch
    from safetensors import safe_open
    file = path/"model.safetensors"
    with safe_open(file, framework="pt", device="cpu") as f:
        t = f.get_tensor(name)
        check(t.dtype in (torch.float16, torch.bfloat16, torch.float32), "dtype")
    # Validate the exact extent against safetensors before mapping the new copy.
    with file.open("rb") as fp:
        size = int.from_bytes(fp.read(8), "little")
        check(0 < size < 100_000_000, "format")
        start, end = json.loads(fp.read(size))[name]["data_offsets"]
    check(end-start == t.numel()*t.element_size() and 0 <= start < end <= file.stat().st_size-8-size, "format")
    raw = torch.from_file(str(file), shared=True, size=file.stat().st_size, dtype=torch.uint8)
    v = raw[8+size+start:8+size+end].view(t.dtype)
    for chunk in v.split(LIMIT):
        chunk.copy_(chunk.float()*factor)
        check(torch.isfinite(chunk).all().item(), "nonfinite")

def merge(left, right, out, model, weight):
    from mergekit.config import MergeConfiguration
    from mergekit.merge import run_merge
    from mergekit.options import MergeOptions
    check(describe(left, model) == describe(right, model), "different")
    one, two = [get(x/"config.json") for x in (left, right)]
    for k in ("model_type","hidden_size","vocab_size","num_hidden_layers","num_attention_heads","num_key_value_heads"):
        check(one.get(k) == two.get(k), "different")
    if model=="mini":
        def vocab(p):
            return get(p/"tokenizer.json")["model"]["vocab"]
        check(vocab(left) == vocab(right), "different")
    config = MergeConfiguration.model_validate({
        "models": [{"model":str(p),"parameters":{"weight":v}} for p,v in ((left,1-weight),(right,weight))],
        "merge_method":"linear","dtype":"float32" if model=="demo" else "bfloat16"})
    opts = MergeOptions(cuda=False, copy_tokenizer=False, trust_remote_code=False, safe_serialization=True,
                        write_model_card=False, quiet=True, out_shard_size=2_000_000_000)
    run_merge(config, str(out), options=opts)
    for p in left.glob("tokenizer*.json"):
        shutil.copyfile(p, out/p.name)
    check(describe(out, model)==describe(left, model), "different")

def convert(src, out, fmt):
    import llama_cpp as lc
    opts = lc.llama_model_quantize_default_params()
    opts.ftype = getattr(lc, "LLAMA_FTYPE_"+{"Q4_K_M":"MOSTLY_Q4_K_M","Q8_0":"MOSTLY_Q8_0","F16":"MOSTLY_F16"}[fmt])
    opts.allow_requantize=True
    opts.nthread=2
    check(lc.llama_model_quantize(os.fsencode(src), os.fsencode(out), opts)==0, "quantize")

def validate(path, model, spec):
    import numpy as np
    # Check all values in bounded chunks. No text or code originates from the planner.
    mapped = None
    if model in GG:
        import gguf
        mapped = {t.name:t for t in gguf.GGUFReader(str(file_for(path,model))).tensors}
    for key, (_, shape) in spec.items():
        seen = 0
        for a in chunks(path, model, key, mapped):
            check(np.isfinite(a).all(), "nonfinite")
            seen += a.size
        check(seen==math.prod(shape), "format")
    result = dict(tensors=len(spec), finite=True, forward=False)
    if model in PAIR:
        from transformers import AutoModelForCausalLM
        import torch
        with torch.inference_mode():
            net = AutoModelForCausalLM.from_pretrained(path, local_files_only=True, trust_remote_code=False,
                                                      use_safetensors=True, dtype="auto").eval()
            out = net(input_ids=torch.tensor([[1, 7, 4, 9]]), use_cache=False).logits
            check(torch.isfinite(out).all().item(), "nonfinite")
            result.update(forward=True, top=int(out[0,-1].argmax()))
    return result

def train_lora(src, out, model, job):
    import torch
    from torch import nn
    from torch.nn.utils import parametrize
    from transformers import AutoModelForCausalLM, AutoTokenizer
    check(model in PAIR, "tool")
    check(set(job).issubset({"model","tool","id","base"}), "tool")
    torch.manual_seed(1214)
    torch.set_num_threads(2)
    original_hash = digest(file_for(src, model))
    net = AutoModelForCausalLM.from_pretrained(src, local_files_only=True,
        trust_remote_code=False, use_safetensors=True, dtype=torch.float32)
    net.requires_grad_(False)
    class LoRA(nn.Module):
        def __init__(self, layer):
            super().__init__()
            self.a = nn.Parameter(torch.randn(4, layer.in_features)*0.02)
            self.b = nn.Parameter(torch.zeros(layer.out_features, 4))
        def forward(self, w):
            return w + (self.b @ self.a)*2
    selected=[]
    for name, layer in list(net.named_modules()):
        if name.endswith(("q_proj","v_proj")) and isinstance(layer,nn.Linear):
            parametrize.register_parametrization(layer,"weight",LoRA(layer))
            selected.append(layer)
    check(bool(selected),"tool")
    if model=="demo":
        train=[[1,4,5,6,7,8,2],[1,5,6,7,8,9,2]]
        valid=[[1,4,5,6,7,8,9,2],[1,6,7,8,9,10,2]]
    else:
        tok=AutoTokenizer.from_pretrained(src,local_files_only=True,trust_remote_code=False)
        def encode(s): return tok.encode(s,add_special_tokens=False)[:96]
        train=[encode(s) for s in [
            "def square(x):\n    return x * x\n",
            "def cube(x):\n    return x ** 3\n",
            "def is_even(n):\n    return n % 2 == 0\n",
            "def absolute(n):\n    return abs(n)\n"]]
        valid=[encode(s) for s in [
            "def double(x):\n    return x * 2\n",
            "def is_odd(n):\n    return n % 2 != 0\n"]]
    def loss(ids):
        x=torch.tensor([ids])
        return net(input_ids=x,labels=x,use_cache=False).loss
    def score():
        net.eval()
        with torch.no_grad(): return sum(float(loss(ids)) for ids in valid)/len(valid)
    before=score()
    params=[p for p in net.parameters() if p.requires_grad]
    opt=torch.optim.AdamW(params,lr=0.01 if model=="demo" else 0.0003)
    steps=40 if model=="demo" else 8
    net.train()
    for i in range(steps):
        opt.zero_grad()
        v=loss(train[i%len(train)])
        check(bool(torch.isfinite(v)),"nonfinite")
        v.backward()
        torch.nn.utils.clip_grad_norm_(params,1.0,error_if_nonfinite=True)
        opt.step()
    after=score()
    check(math.isfinite(after) and math.isfinite(before),"nonfinite")
    check(after<before,"no_gain")
    for layer in selected:
        parametrize.remove_parametrizations(layer,"weight",leave_parametrized=True)
    net.save_pretrained(out,safe_serialization=True,max_shard_size="20GB")
    for item in src.iterdir():
        if item.name.startswith("tokenizer") and item.is_file():
            shutil.copyfile(item,out/item.name)
    check(digest(file_for(src, model))==original_hash,"checksum")
    check(digest(file_for(out, model))!=original_hash,"unchanged")
    return dict(lossBefore=before,lossAfter=after,trainSteps=steps,loraRank=4,
                trainable=sum(p.numel() for p in params),baseSha256=original_hash,
                sha256=digest(file_for(out,model)))


def perform(job, root):
    model, op, uid = job["model"], job["tool"], job["id"]
    check(model in (*SOURCES, "demo") and model!="peer", "model")
    check(re.fullmatch("[a-f0-9]{12}", uid), "id")
    index = root/"index.json"
    if op=="prepare" and not index.exists():
        with tempfile.TemporaryDirectory(dir=root) as temp:
            tmp = Path(temp)/"original"
            tmp.mkdir()
            load_base(tmp, model)
            spec = describe(tmp, model)
            original = root/"original"
            if original.exists():
                check(describe(original, model)==spec, "format")
            else:
                tmp.rename(original)
            source = dict(repo=SOURCES[model][0],revision=SOURCES[model][1],file=SOURCES[model][2]) if model in SOURCES else dict(seed=1214)
            put(index, dict(active="original", source=source, versions=[dict(id="original",tool="prepare")], keys=sorted(spec)))
    check(index.exists(), "missing")
    reg = get(index)
    versions, current = reg["versions"], reg["active"]
    check(VERSION.fullmatch(current), "version")
    src = root/current
    file = file_for(src,model)
    spec = describe(src, model)
    if op=="prepare":
        return dict(tensors=len(spec), size=file.stat().st_size)
    check(current==job.get("base"), "stale")
    name = job.get("tensor")
    if op in ("read_weights","analyze_layers","modify_weights","compare_weights"):
        check(check_name(name) in spec, "tensor")
        dtype, shape = spec[name]
    if op=="read_weights":
        sample = next(chunks(src, model, name))[:8]
        return dict(tensor=name, dtype=dtype, shape=shape, sample=[float(x) for x in sample])
    if op=="analyze_layers":
        return dict(dtype=dtype, shape=shape, **stats(src,model,name))
    if op in ("rollback_model","compare_weights"):
        version = job.get("version")
        check(isinstance(version,str) and VERSION.fullmatch(version) and
              any(v["id"]==version for v in versions), "version")
        other = root/version
        old = describe(other, model)
        check(set(spec)==set(old) and all(spec[k][1]==old[k][1] for k in spec), "different")
        if op=="compare_weights":
            return stats(src,model,name,other)
        reg.update(active=version)
        put(index,reg)
        return dict(previous=current, active=version)
    if op=="test_model":
        return validate(src,model,spec)
    check(len(versions)<40, "limit")
    check(not (root/uid).exists(), "duplicate")
    meta = dict(id=uid, tool=op, parent=current)
    result = {}
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        out = Path(tmp)/"copy"
        out.mkdir()
        dest = file_for(out,model)
        if op in ("modify_weights", "save_model"):
            room(root, file.stat().st_size)
            for item in src.iterdir():
                if item.name in ("model.gguf","model.safetensors","config.json","tokenizer_config.json","tokenizer.json","generation_config.json"):
                    shutil.copyfile(item, out/item.name)
            if op=="modify_weights":
                factor = job["factor"]
                check(type(factor) in (int,float) and 0.5<=factor<=1.5 and factor!=1, "factor")
                (scale_gg if model in GG else scale_safe)(out,name,factor)
                result = stats(out,model,name,src)
                check(result["rmsChange"]>0, "unchanged")
                meta.update(tensor=name, factor=factor)
            else:
                meta["sha256"]=digest(dest)
                check(meta["sha256"]==digest(file), "checksum")
                result.update(sha256=meta["sha256"], path=str(root/uid/dest.name))
        elif op=="train_lora":
            room(root,3*file.stat().st_size)
            result=train_lora(src,out,model,job)
            meta.update(result)
            result.update(validate(out,model,describe(out,model)))
        elif op=="merge_models":
            weight = job["weight"]
            check(model in PAIR and type(weight) in (int,float) and 0<weight<1, "different")
            room(root, 3*file.stat().st_size)
            other = Path(tmp)/"peer"
            other.mkdir()
            load_base(other, PAIR[model])
            merge(src, other, out, model, weight)
            meta.update(weight=weight)
            result = validate(out,model,describe(out,model))
        elif op=="quantize_model":
            fmt=job["format"]
            check(model in GG and fmt in ("F16","Q4_K_M","Q8_0"), "format")
            size = sum(math.prod(s) for _,s in spec.values())
            room(root, int(size*{"F16":2.1,"Q4_K_M":0.85,"Q8_0":1.25}[fmt]))
            convert(file, dest, fmt)
            meta.update(format=fmt)
        else:
            raise Stop("tool")
        written = describe(out, model)
        check(set(spec)==set(written) and all(spec[k][1]==written[k][1] for k in spec), "different")
        result.update(size=dest.stat().st_size)
        out.rename(root/uid)
        reg.update(active=uid)
        versions.append(meta)
        put(index,reg)
        return result

# This runs in a separate CPU process. Nothing is installed into the chat environment.
PACKAGES = ["gguf==0.19.0", "numpy==2.5.5", "huggingface_hub==1.33.0",
            "safetensors==0.6.2", "transformers==5.6.2", "mergekit==0.1.5"]
def main():
    job = json.loads(base64.b64decode(sys.argv[1]))
    root = LAB/job["model"]
    status = root/"status.json"
    def report(state, **fields):
        put(status, dict(id=job["id"], tool=job["tool"], state=state, **fields))
    try:
        if len(sys.argv)==2:
            env = LAB/"runtime2"
            py = env/"bin/python"
            def run(*args, timeout=1000):
                subprocess.run(args,check=True,timeout=timeout,stdin=subprocess.DEVNULL)
            if not (env/".complete").exists():
                report("running",stage="install")
                room(root,3_800_000_000)
                # Hosted notebooks can omit Debian's ensurepip package. Install
                # directly into the isolated interpreter with the host's pip.
                run(sys.executable,"-I","-m","venv","--without-pip",str(env))
                run(sys.executable,"-I","-m","pip","--python",str(py),"install","pip==25.2")
                run(py,"-I","-m","pip","install","--index-url","https://download.pytorch.org/whl/cpu","torch==2.8.0")
                deps = [("numpy==2.2.6" if pk.startswith("numpy==") and sys.version_info[:2]<(3,12) else pk) for pk in PACKAGES]
                run(py,"-I","-m","pip","install",*deps)
                (env/".complete").touch()
            if job["tool"]=="quantize_model" and not (env/".llama").exists():
                report("running",stage="llama")
                os.environ.update(CMAKE_ARGS="-DGGML_NATIVE=OFF -DGGML_OPENMP=OFF -DLLAMA_CURL=OFF -DGGML_CCACHE=OFF", CMAKE_BUILD_PARALLEL_LEVEL="2")
                run(py,"-I","-m","pip","install","llama-cpp-python==0.3.38",timeout=2400)
                (env/".llama").touch()
            report("running",stage=job["tool"])
            run(py,"-I",__file__,sys.argv[1],"isolated",timeout=3000)
        else:
            result = perform(job,root)
            report("done", result=result)
    except Stop as error:
        report("failed",reason=str(error))
    except Exception as error:
        import traceback
        traceback.print_exc()
        report("failed",reason="runtime",detail=type(error).__name__)

if __name__=="__main__":
    main()
