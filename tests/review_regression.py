"""Disposable real UI regression. Pass a directory with astronaut/chelsea/coffee PNGs."""
from pathlib import Path
from tempfile import TemporaryDirectory
import shutil,time,hashlib,sys
from PIL import Image
from PySide6.QtCore import QItemSelectionModel, Qt
from PySide6.QtWidgets import QApplication,QMessageBox
import windows_entry
windows_entry.APP=Path.cwd()/'app'; windows_entry.MODELS=Path.cwd()/'not-included'
app=QApplication(['qa','-platform','offscreen'])
Window=windows_entry.register_window()
from photosweep.ui import CategoryBatchDialog
from photosweep.cache import Cache
from photosweep.domain import Control
from contextlib import closing
p=Path(sys.argv[1])
qa=Path(sys.argv[2])
def spin(pred,secs=20):
 end=time.monotonic()+secs
 while not pred() and time.monotonic()<end:
  app.processEvents();time.sleep(.015)
 assert pred(),'timeout'
def saved(profile, targets, value):
 with closing(Cache(profile)) as cache:
  result=cache.load_result()
 by={r.path:r.override for r in result.records}
 assert all(by[r.path]==v for r,v in zip(targets,value)),(by,value)
with TemporaryDirectory(prefix='photosweep-ui-',dir=qa) as temp:
 root=Path(temp); photos=root/'photos';photos.mkdir(); profile=root/'profile';profile.mkdir()
 for name in ('astronaut.png','chelsea.png','coffee.png'):
  im=Image.open(p/name).convert('RGB');im.thumbnail((640,640));im.save(photos/name)
  stem=Path(name).stem
  if stem=='astronaut':
   im.resize((im.width*2,im.height*2),Image.Resampling.BICUBIC).save(photos/f'{stem}-big.png')
   im.transpose(Image.Transpose.ROTATE_90).save(photos/f'{stem}-rotate.png')
  else: shutil.copyfile(photos/name,photos/f'{stem}-copy.png')
 w=Window(directory=profile,models=root/'empty',restore_async=False)
 w.resize(1280,820);w.add_folder(path=str(photos));w.show();app.processEvents()
 w.start_button.click();spin(lambda:not w.busy(),60)
 assert w.result and not w.result.warnings,(w.result.warnings if w.result else 'missing result')
 g=next(g for g in w.result.groups if any('astronaut' in r.name for r in g.members))
 assert len(w.result.groups)==3 and g.keeper.name=='astronaut.png' and g.keeper_review
 print('actual groups:',[(x.keeper.name,len(x.members),x.keeper_review) for x in w.result.groups],flush=True)
 # Mark suggestion may choose exact copies elsewhere, not unconfirmed visual copies.
 w.mark_duplicates(False,suggested=True)
 assert not any(r.path in w.marked for r in g.members)
 w.marked.clear();w.update_selection()
 row=w.group_model.groups.index(g);idx=w.group_model.index(row,0);w.group_list.setCurrentIndex(idx);app.processEvents()
 big=next(r for r in g.members if 'big.png' in r.name)
 w.zoom(big,g);spin(lambda:w.browser and not w.browser.view.request and not w.browser.reference.request)
 b=w.browser;assert b.link_button.isEnabled()
 b.fullscreen();app.processEvents()
 b.view.zoom_steps(5);b.sync_view(b.view);app.processEvents()
 a,c=b.view.linked_state(),b.reference.linked_state();assert abs(a[2]-c[2])<.06,(a,c)
 # Test mirrored RTL layout and clipping at normalized edges.
 b.setLayoutDirection(Qt.LayoutDirection.RightToLeft);app.processEvents()
 for x,y in ((.68,.36),(.05,.05),(.98,.98)):
  b.view.centerOn(b.view.item.boundingRect().width()*x,b.view.item.boundingRect().height()*y)
  b.sync_view(b.view);app.processEvents();a,c=b.view.linked_state(),b.reference.linked_state()
  assert abs(a[0]-c[0])<.035 and abs(a[1]-c[1])<.035,(a,c)
 b.setLayoutDirection(Qt.LayoutDirection.LeftToRight);app.processEvents()
 b.link_button.click();state=b.reference.linked_state();b.view.zoom_steps(2);b.sync_view(b.view);assert b.reference.linked_state()==state
 b.link_button.click();b.toggle_mark();marks=set(w.marked);assert big.path in marks
 delta=1 if b.next_group.isEnabled() else -1
 b.move_group(delta);spin(lambda:not b.view.request and not b.reference.request)
 assert b.isFullScreen() and b.group is not g and w.group is b.group and set(w.marked)==marks
 chosen=[]; original_act=w.act
 w.act=lambda action,context,records,*a,**k: chosen.extend((action,context,[r.path for r in records]))
 b.recycle();assert chosen==['recycle','duplicates',[b.current.path]],chosen
 w.act=original_act
 b.move_group(-delta);spin(lambda:not b.view.request and not b.reference.request)
 assert b.group is g and b.isFullScreen() and set(w.marked)==marks
 i=next(i for i,r in enumerate(b.records) if '-rotate.png' in r.name)
 b.go(i);spin(lambda:not b.view.request and not b.reference.request)
 assert b.link_button.isEnabled()
 b.manual_transform(1);assert not b.link_button.isEnabled()
 b.manual_transform(-1);assert b.link_button.isEnabled()
 b.grab().save(str(qa/'viewer-small.png'))
 b.close();app.processEvents()
 w.show_page(2);app.processEvents()
 records=w.photo_model.records;targets=[r for r in records if 'chelsea' in r.name]+[big]
 # User had a prior manual classification, which undo must preserve.
 w.set_category(targets[0],'Receipts')
 original=[r.override for r in targets];marks=set(w.marked)
 checksum=hashlib.sha256(Path(big.path).read_bytes()).hexdigest()
 dialog=CategoryBatchDialog(w,w.photo_model.records);dialog.resize(750,500);dialog.show();app.processEvents()
 for r in targets:
  ix=dialog.model.index(dialog.model.records.index(r),0);dialog.grid.selectionModel().select(ix,QItemSelectionModel.SelectionFlag.Select)
 dialog.category.setCurrentIndex(dialog.category.findData('Documents'));app.processEvents()
 assert set(w.marked)==marks and set(dialog.selection())==set(targets)
 assert dialog.apply_button.isEnabled(),dialog.count.text()
 dialog.grab().save(str(qa/'batch-small.png'))
 selected=dialog.selection();dialog.close();app.processEvents()
 assert w.set_categories(selected,'Documents',batch=True);spin(lambda:not w.busy())
 assert all(r.override=='Documents' for r in targets) and big.path not in w.marked
 assert hashlib.sha256(Path(big.path).read_bytes()).hexdigest()==checksum
 saved(profile, targets,['Documents']*len(targets))
 assert w.category_undo_button.isEnabled();w.undo_category_change();spin(lambda:not w.busy())
 assert [r.override for r in targets]==original
 saved(profile,targets,original)
 assert w.set_categories(targets,'Documents',batch=True);spin(lambda:not w.busy())
 r1,r2=targets[:2];Path(r2.path).touch()
 original_warning=QMessageBox.warning;QMessageBox.warning=lambda *a:None
 try:
  assert w.set_categories([r1,r2],'Photos',batch=True)
  spin(lambda:not w.busy())
 finally: QMessageBox.warning=original_warning
 assert all(r.override=='Documents' for r in targets)
 saved(profile,targets,['Documents']*len(targets))
 # Remove an exact group on controlled copies; full-screen review should
 # move to a remaining group, and quarantine should be reversible.
 from photosweep import operations
 group=next(g for g in w.result.groups if g.exact)
 copy=group.members[1]
 w.zoom(copy,group);spin(lambda:w.browser and not w.browser.view.request and not w.browser.reference.request)
 browser=w.browser;browser.fullscreen();app.processEvents()
 quarantine=root/'quarantine';quarantine.mkdir()
 outcome=operations.apply([copy],w.result.sources,profile,'quarantine',quarantine,w.result.groups,Control(),exact_only=True)
 assert outcome['successes']==[copy.path] and not Path(copy.path).exists(),outcome
 w.action_done(outcome);spin(lambda:w.browser and not w.browser.view.request and not w.browser.reference.request)
 assert w.browser is browser and browser.isFullScreen() and browser.group is not group
 browser.close();app.processEvents()
 recovery=operations.restore_last(profile,Control());assert recovery['successes']==[copy.path] and Path(copy.path).exists()
 print('UI PASS: actual scan, link zoom/pan including RTL and clipped edges, rotated views/mismatch protection, group navigation fullscreen, scoped Delete, suggested selection guard, batch selection, persistent atomic updates, undo, rollback.',flush=True)
 w.close();app.processEvents()

# Verify saved automatic categories and unchanged intake matching after reopening.
from dataclasses import replace
from photosweep.domain import Source,Settings
from photosweep.scanner import Scanner
from photosweep.basic_types import BASIC
with TemporaryDirectory(prefix="photosweep-intake-",dir=qa) as temp:
 root=Path(temp);old=root/"archive";new=root/"incoming";old.mkdir();new.mkdir();profile=root/"catalogue"
 im=Image.open(p/"astronaut.png").convert("RGB");im.thumbnail((400,400));im.save(old/"original.png")
 im.transpose(Image.Transpose.ROTATE_90).save(new/"rotated.png")
 settings=Settings(mode="picture",classify=False,threshold=95,workers=1)
 models=root/"none";scanner=Scanner(profile,models)
 scanner.run([Source(str(old))],settings)
 sources=[Source(str(old),True),Source(str(new))];opts=replace(settings,intake=True)
 first=scanner.run(sources,opts);second=scanner.run(sources,opts)
 assert first.groups and second.groups and second.diagnostics["counts"].get("reused_intake_comparison")==1
 assert first.groups[0].keeper.is_ref and second.groups[0].keeper.is_ref
 with closing(Cache(profile)) as c:
  record=second.groups[0].keeper;record.category="Documents";record.class_version=BASIC;record.reason="Aligned text lines on a paper-like page"
  c.update_metadata(record,("category","class_version","reason"));c.commit()
  restored=c.load_result();assert next(r for r in restored.records if r.id==record.id).kind=="Documents"
 Image.new("RGB",im.size,"#993366").save(new/"rotated.png")
 changed=scanner.run(sources,opts);assert not changed.diagnostics["counts"].get("reused_intake_comparison")
 print("Intake reuse and category restoration pass.")

# A cheap thumbnail, file size or partial hash cannot donate an OCR decision.
from photosweep.deep_text import exact_reading_keys
from photosweep.domain import Record
from collections import Counter
with TemporaryDirectory(prefix="photosweep-text-hash-",dir=qa) as temp:
 root=Path(temp);raw=b"A"*100000;big=bytearray(b"B"*1000000);other=bytearray(big);other[300000]=1
 files=[]
 for name,data in (("a.jpg",raw),("b.jpg",raw),("c.jpg",big),("d.jpg",other)):
  path=root/name;path.write_bytes(data);st=path.stat();files.append(Record(str(path),st.st_size,st.st_mtime_ns,st.st_ctime_ns,st.st_dev,st.st_ino,str(root)))
 counts=Counter();keys=exact_reading_keys([(r,False) for r in files],Control(),lambda *a:None,counts)
 assert files[0] in keys and keys[files[0]]==keys[files[1]]
 assert files[2] not in keys and files[3] not in keys and files[2].sample==files[3].sample and files[2].digest!=files[3].digest
 print("Exact OCR sharing: matching bytes only; matching partial hash rejected.")
