"""Stress 40,000 distinct files with an exact-mode scan (not a visual matching benchmark)."""
from pathlib import Path
from tempfile import TemporaryDirectory
import io,time
from PIL import Image
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QTimer
import windows_entry
windows_entry.APP=Path.cwd()/'app';windows_entry.MODELS=Path.cwd()/'not-included'
app=QApplication(['scale-qa','-platform','offscreen'])
Window=windows_entry.register_window()
from photosweep.ui import CategoryBatchDialog
from photosweep.cache import Cache
from contextlib import closing
def spin(pred,secs):
 end=time.monotonic()+secs
 while not pred() and time.monotonic()<end:
  app.processEvents();time.sleep(.005)
 assert pred(),'timeout'
with TemporaryDirectory(prefix='photosweep-40k-') as temp:
 root=Path(temp);photos=root/'photos';photos.mkdir();profile=root/'profile';profile.mkdir()
 payloads=[]
 for i in range(8):
  data=io.BytesIO();Image.new('RGB',(24,24),(15+i*20,100,170)).save(data,format='PNG');payloads.append(data.getvalue())
 for i in range(40000):
  (photos/f'photo-{i:05d}.png').write_bytes(payloads[i%8])
 w=Window(directory=profile,models=root/'empty',restore_async=False)
 w.resize(1100,700);w.add_folder(path=str(photos));w.mode.setCurrentIndex(w.mode.findData('exact'));w.show();app.processEvents()
 start=time.monotonic();w.start_button.click()
 spin(lambda:not w.busy(),180)
 assert w.result and len(w.result.records)==40000 and len(w.result.groups)==8 and not w.result.warnings
 print(f'40,000 actual small files, exact scan and UI: {time.monotonic()-start:.2f}s',flush=True)
 w.show_page(2);app.processEvents()
 start=time.monotonic();dialog=CategoryBatchDialog(w,w.photo_model.records);dialog.show();app.processEvents()
 dialog.grid.selectAll();app.processEvents()
 records=dialog.selection();assert len(records)==40000 and not w.marked
 print(f'40,000-photo selection dialog open/select: {time.monotonic()-start:.3f}s',flush=True)
 dialog.close();app.processEvents()
 heartbeats=[];timer=QTimer();timer.setInterval(50);timer.timeout.connect(lambda:heartbeats.append(time.monotonic()));timer.start()
 start=time.monotonic();assert w.set_categories(records,'Screenshots',batch=True);spin(lambda:not w.busy(),180)
 duration=time.monotonic()-start;timer.stop()
 assert all(r.override=='Screenshots' for r in w.result.records) and not w.marked
 with closing(Cache(profile)) as cache:
  restored=cache.load_result()
 assert len(restored.records)==40000 and all(r.override=='Screenshots' for r in restored.records)
 gap=max((y-x for x,y in zip(heartbeats,heartbeats[1:])),default=0)
 print(f'40,000-photo atomic correction: {duration:.2f}s; longest measured UI timer gap {gap:.3f}s; persisted all and no removal marks',flush=True)
 # A cancelled undo must leave the full result intact.
 w.undo_category_change();w.stop();spin(lambda:not w.busy(),180)
 assert all(r.override=='Screenshots' for r in w.result.records)
 print('40,000-photo undo cancellation left the saved correction intact',flush=True)
 w.undo_category_change();spin(lambda:not w.busy(),180)
 assert all(r.override=='' for r in w.result.records)
 print('40,000-photo undo completed',flush=True)
 w.close();app.processEvents()
