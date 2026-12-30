"""Quality control on supplied public photos and generated negative controls."""
from pathlib import Path
from tempfile import TemporaryDirectory
from PIL import Image,ImageDraw
from photosweep.domain import Record,Control,Cancelled
from photosweep.quality import resized_preference,ResolutionBudget
from collections import Counter
import sys,numpy as np
p=Path(sys.argv[1]); totals=Counter()
def r(path):
 st=path.stat()
 a=Record(str(path),st.st_size,st.st_mtime_ns,st.st_ctime_ns,st.st_dev,st.st_ino,str(path.parent))
 with Image.open(path) as im:a.width,a.height=im.size
 return a
def pref(a,b,t=0,budget=None,control=None):
 return resized_preference(a,b,t,99,budget or ResolutionBudget(),control or Control())[0]
with TemporaryDirectory(prefix='photosweep-qa-') as d:
 d=Path(d)
 for inp in sorted(p.iterdir()):
  image=Image.open(inp).convert('RGB')
  if min(image.size)<256:continue
  image.thumbnail((780,780))
  image=image.crop((0,0,image.width//2*2,image.height//2*2))
  low=image.resize(tuple(x//2 for x in image.size),Image.Resampling.LANCZOS)
  if min(low.size)<128:continue
  true=d/'true-larger.png';small=d/'small.png';large=d/'large.png';lp=d/'large.jpg';tp=d/'true.jpg'
  image.save(true);low.save(small)
  for kernel in (Image.Resampling.BILINEAR,Image.Resampling.BICUBIC,Image.Resampling.LANCZOS,Image.Resampling.NEAREST):
   low.resize(tuple(x*2 for x in low.size),kernel).save(large)
   a,b=r(large),r(small);got=pref(a,b)
   totals['lossless upscales']+=1;totals['lossless recognized']+=got is b
   assert got is None or got is b
  a,b=r(true),r(small);totals['native controls']+=1
  assert pref(a,b) is None,(inp,'incorrect native promotion')
  low.resize(tuple(x*2 for x in low.size),Image.Resampling.BICUBIC).save(lp,quality=93)
  a,b=r(lp),r(small);totals['lossy upscales']+=1;totals['lossy recognized']+=pref(a,b) is b
  image.save(tp,quality=92);a,b=r(tp),r(small);totals['native lossy controls']+=1
  assert pref(a,b) is None,(inp,'incorrect native promotion JPEG')
  # JPEG+EXIF provenance on genuine larger source outweighs uncertain interpolation.
  a,b=r(lp),r(small);a.camera='Camera';a.exif_time='2026:12:24 10:00:00';assert pref(a,b) is None
  totals['metadata safeguards']+=1
  # Orientation is matched before comparing sample coordinates.
  low.resize(tuple(x*2 for x in low.size),Image.Resampling.BICUBIC).transpose(Image.Transpose.ROTATE_90).save(large)
  a,b=r(large),r(small)
  if pref(a,b,5) is b:totals['rotated recognized']+=1
  totals['rotated upscales']+=1
  low.resize(tuple(x*2 for x in low.size),Image.Resampling.BICUBIC).transpose(Image.Transpose.FLIP_LEFT_RIGHT).save(large)
  a,b=r(large),r(small)
  if pref(a,b,1) is b:totals['mirrored recognized']+=1
  totals['mirrored upscales']+=1
  assert pref(a,b,1,budget=ResolutionBudget(0)) is None
  totals['budget safeguards']+=1
 # Inconclusive smooth images, unrelated and noisy sharp native texture.
 for seed in range(8):
  rng=np.random.default_rng(seed)
  pattern=rng.integers(0,256,(512,512,3),dtype=np.uint8)
  true=Image.fromarray(pattern,'RGB');true.save(d/'native.png')
  true.resize((256,256),Image.Resampling.LANCZOS).save(d/'derivative.png')
  assert pref(r(d/'native.png'),r(d/'derivative.png')) is None
  totals['synthetic native controls']+=1
 smooth=Image.new('RGB',(256,256),'#667799');smooth.save(d/'smooth.png');smooth.resize((512,512)).save(d/'larger.png')
 assert pref(r(d/'larger.png'),r(d/'smooth.png')) is None
 totals['smooth controls']+=1
 # Artificial added detail is not proof of genuine higher resolution; abstain rather than assume.
 lp=Image.open(p/'astronaut.png').convert('RGB').resize((256,256));lp.save(d/'small.png')
 enlarged=lp.resize((512,512),Image.Resampling.BICUBIC)
 pixels=np.asarray(enlarged,dtype=np.int16)+np.random.default_rng(9).integers(-12,13,(512,512,3))
 Image.fromarray(np.clip(pixels,0,255).astype(np.uint8)).save(d/'augmented.png')
 assert pref(r(d/'augmented.png'),r(d/'small.png')) is None
 a,b=r(d/'augmented.png'),r(d/'small.png')
 # Changed file must not influence the ranking, even if previously analyzed.
 Path(a.path).touch(); assert pref(a,b) is None
 totals['unproven detail/modified file safeguards']+=2
 print(dict(totals),flush=True)
