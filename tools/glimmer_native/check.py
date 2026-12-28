"""Compare the locally built library against unpacked integers, offline.

Uses a handful of output channels from every real matrix in the pinned file.
Do not point --library at a file from a model download.
"""
import argparse
import json
import os
from pathlib import Path
import sys

os.environ.update(CUDA_VISIBLE_DEVICES='-1', HF_HUB_OFFLINE='1')
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from tools.glimmer_w4 import Kernels
from tools.portable_glimmer import checked, stamp


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--library', required=True, type=Path)
    parser.add_argument('--library-sha256', required=True)
    parser.add_argument('--model', required=True, type=Path)
    args = parser.parse_args()
    kernel = Kernels(args.library, args.library_sha256, 4)
    rows = json.loads((ROOT / 'data/portable-glimmer.json').read_bytes())
    spec = next(r for r in rows if r['model'] == 'w4a8')
    mark = checked(args.model, spec['files'][0])
    import torch
    from safetensors import safe_open
    torch.set_num_threads(2)
    torch.manual_seed(92)
    total = 0
    runs = 0
    with torch.inference_mode(), safe_open(str(args.model), framework='pt', device='cpu') as file:
        kernel.prepare()
        names = [s[:-len('weight_s_rel')] for s in file.keys() if s.endswith('weight_s_rel')]
        for i, name in enumerate(names):
            def sample(key):
                data = file.get_slice(name + key)
                count = data.get_shape()[0]
                start = i * 97 % (count - 11)
                return data[start:start+12].contiguous()
            codes = sample('weight')
            scale = sample('weight_s_rel')
            channel = sample('weight_s_channel')
            book = file.get_tensor(name + 'weight_codebook')
            matrix = kernel.matrix(codes, scale, book, channel)
            k = codes.shape[1] * 2
            # Independent expanded reference: signed input, low nibble first;
            # the dot product itself uses neither our DLL nor an 8-bit GEMM.
            indices = torch.stack((codes & 15, (codes >> 4) & 15), dim=-1).long().reshape(12, k)
            values = book.float().reshape(-1)[indices] * scale.float().repeat_interleave(16, dim=-1)
            reference = values.round().clamp(-127, 127).long().t().contiguous()
            shapes = [1, 2+i%7, 9+i%11]
            if not i:
                shapes.extend((16, 23, 32, 63, 127, 191, 192, 223, 255, 256, 257, 512))
            for m in shapes:
                x = torch.randn(1, m, k)
                if m > 1:
                    x[0,0].zero_()
                if m > 2:
                    x[0,1].mul_(1.e-30)
                if m > 3:
                    x[0,2].mul_(1.e8)
                got = kernel.linear(matrix, x)
                z = kernel.q._rotate_activation(x, kernel.h, 256).reshape(-1,k)
                activation, factor = kernel.q.quantize_int8_rowwise(z)
                want = (activation.long() @ reference).float() * (factor.float() * channel.reshape(1,-1))
                if not torch.equal(got[0], want):
                    raise RuntimeError(f'{name} rows={m} failed exact FP32 comparison')
                total += got.numel()
                runs += 1
        if len(names) != 452 or mark != stamp(args.model):
            raise RuntimeError('Unexpected or changed weight layout')
    print('PASS', len(names), 'matrices;', runs, 'calls;', total, 'sampled results, exact FP32 match')


if __name__ == '__main__':
    main()
