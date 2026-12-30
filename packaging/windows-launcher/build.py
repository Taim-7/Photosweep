"""Build PhotoSweep.exe from pinned source without GitHub Actions or bundled dependencies."""
import argparse,hashlib,os,pathlib,shutil,subprocess,zipfile
D=pathlib.Path(__file__).resolve().parent
def main():
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('--source-dir',type=pathlib.Path);p.add_argument('--repo',type=pathlib.Path,default=D.parents[1]);p.add_argument('--windres',default='x86_64-w64-mingw32-windres');p.add_argument('--preprocessor');p.add_argument('--go',default='go');p.add_argument('--output',type=pathlib.Path,default=D/'PhotoSweep.exe');args=p.parse_args()
 root=(args.source_dir or args.repo).resolve()
 def read(n):
  path=(root/n).resolve()
  if not path.is_relative_to(root):raise ValueError('Unsafe source path: '+n)
  return path.read_bytes()
 manifest=read('SOURCE_MANIFEST.sha256')
 dat={'source/SOURCE_MANIFEST.sha256':manifest}
 for line in manifest.decode('ascii').splitlines():
  h,n=line.split('  ',1);x=read(n)
  if 'source/'+n in dat:raise ValueError('Duplicate source: '+n)
  if hashlib.sha256(x).hexdigest()!=h:raise ValueError('Changed source: '+n)
  dat['source/'+n]=x
 if len(dat)!=113:raise ValueError('Incomplete source')
 for n in ['windows_entry.py','smoke.py','requirements-win64.txt','Optional orientation.txt']:dat[n]=(D/n).read_bytes()
 for n in ['build.py','main.go','main_test.go','go.mod','downloads.json','PhotoSweep.rc','PhotoSweep.manifest','README.md','Go-NOTICES.txt']:dat['launcher-source/'+n]=(D/n).read_bytes()
 dat['launcher-source/PhotoSweep-app.ico']=dat['source/app/app.ico'];dat['licences/Go-NOTICES.txt']=dat['launcher-source/Go-NOTICES.txt']
 with zipfile.ZipFile(D/'payload.zip','w',compression=zipfile.ZIP_DEFLATED) as z:
  for n,v in sorted(dat.items()):
   i=zipfile.ZipInfo(n,(2026,12,24,0,0,0));i.compress_type=zipfile.ZIP_DEFLATED;z.writestr(i,v)
 (D/'app.ico').write_bytes(dat['source/app/app.ico'])
 cmd=[args.windres]
 if args.preprocessor:cmd.extend(['--preprocessor='+args.preprocessor,'--preprocessor-arg=-E','--preprocessor-arg=-x','--preprocessor-arg=c'])
 subprocess.run(cmd+['-i','PhotoSweep.rc','-o','resource_windows_amd64.syso'],cwd=D,check=True)
 subprocess.run([args.go,'build','-buildvcs=false','-trimpath','-ldflags','-s -w -buildid=','-o',str(args.output.resolve()),'.'],cwd=D,check=True,env={**os.environ,'GOOS':'windows','GOARCH':'amd64','CGO_ENABLED':'0','GOTOOLCHAIN':'local'})
 print(args.output,hashlib.sha256(args.output.read_bytes()).hexdigest())
if __name__=='__main__':main()
