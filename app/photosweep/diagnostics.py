"""Build a shareable report from typed fields, never from logs, filenames or raw exception text."""
from collections import Counter
from pathlib import Path
import platform
import sys
import json
from .domain import CATEGORIES,MODES,IMAGE_EXTS,LOCAL_TEXT_FILES
from . import __version__
STAGES={'Checking which images contain text','Checking identical text images','Starting text recognition','Reading text in uncertain images','Checking library fingerprints','Listing files','Checking saved analysis','Reading photos','Checking file samples','Verifying full file contents',
        'Comparing photos','Verifying duplicate groups','Checking previous duplicate matches','Saving duplicate comparison state',
        'Reusing unchanged duplicate matches','Saving catalogue','Starting the photo model','Sorting photo types',
        'Reusing saved photo types','Indexing library fingerprints','Matching the new folder','Suggesting photo types','Checking labelled copies','Classifying photo types','Checking identical image pixels',
        'Opening scan results','Preparing result views','Starting scan process','Opening saved scan','Stopping'}
COUNTS={'ocr_retained','ocr_camera_candidates','ocr_camera_review','ocr_camera_checked','ocr_camera_receipts','ocr_receipt_rechecked','ocr_camera_pixel_review','ocr_unavailable','ocr_skipped_layout','ocr_skipped_large','ocr_cached','ocr_candidates','ocr_exact_reused','ocr_duplicate_sample_checks','ocr_duplicate_full_checks','ocr_checked','ocr_labels','ocr_failures','sort_basic_workers','pixel_preview_reads','pixel_full_reads','pixel_labels','pixel_conflicts','sort_eligible','sort_model_cached','sort_model_prepared','sort_model_exact_reused','sort_basic_cached','sort_basic_examined','label_candidates','label_samples','label_full_reads','label_conflicts','library_files_examined','different_size_skipped','different_sample_skipped','unchanged_catalogue','new_catalogue','changed_catalogue','library_image_reads','folder_image_reads','skipped_links','skipped_recovery_items',
        'unavailable_library_folders','reused_intake_groups','reused_intake_comparison','indexed_visual_templates','direct_visual_checks','suggested_types','unresolved_types',
        'missing_since_last_scan','archive_folders','incoming_folders','metadata_checks','source_folders'}
ACTIONS={'scan','compare','stop','pause','resume','category','undo_category','quarantine','recycle','copy','restore','failure','add_to_library'}
def safe_counts(value,keys):
    return {k:v for k,v in value.items() if k in keys and type(v) in (int,float) and 0<=v<1.e14} if isinstance(value,dict) else {}
def report(result,models,actions,state,stages=None,failure=""):
    payload={'version':__version__,'schema':2,'os':platform.system(),'python':'.'.join(map(str,sys.version_info[:3])),
             'status':state if state in {'idle','running','cancelled','failed','complete','restored','partial'} else 'idle',
             'model_files':{'vision':all((models/n).is_file() for n in ('vision_model.onnx','categories.npz')),
                            'orientation':(models/'photo_orientation.onnx').is_file(),
                            'ocr':all((models/n).is_file() for n in LOCAL_TEXT_FILES)},
             'session_actions':safe_counts(actions,ACTIONS)}
    payload['last_attempt_progress']={k:v for k,v in (stages or {}).items() if k in STAGES and type(v) is list and len(v)==2 and all(type(n) is int for n in v)}
    if failure in {'library_offline','access_denied','storage','unavailable','busy','worker_exited','task_stopped'}: payload['failure']=failure
    if result:
        s=result.settings
        payload['last_result']={'cancelled':result.cancelled,'mode':s.mode if s.mode in MODES else 'other',
            'comparison':bool(s.intake),'threshold':s.threshold,'scaled':s.scaled,'rotated':s.rotated,'mixed':s.mixed,
            'careful':s.careful,'wide_search':s.wider_search,'workers':s.workers,'photos_only':s.photos_only,
            'model_sort':s.classify,'basic_types':s.basic_types,'read_text_requested':bool(s.text_types),'minimum_size':s.min_size,
            'exclude_pattern_count':len(s.exclusions.splitlines()),'device':s.ai_device if s.ai_device in ('auto','gpu','cpu') else 'other',
            'sources':len(result.sources),'protected_folders':sum(x.protected for x in result.sources),'files':len(result.records),
            'protected_files':sum(r.is_ref for r in result.records),'exact_groups':sum(g.exact for g in result.groups),
            'other_groups':sum(not g.exact for g in result.groups),'cached_images':result.cached,'elapsed_s':round(result.elapsed,2),
            'warnings':len(result.warnings),'unreadable':sum(bool(r.error) for r in result.records),
            'types':dict(Counter(r.kind if r.kind in CATEGORIES else 'Other' for r in result.records)),
            'counts':safe_counts(result.diagnostics.get('counts'),COUNTS),'stage_seconds':safe_counts(result.diagnostics.get('seconds'),STAGES)}
        # Distinguish missing data, cached decisions and unattempted passes.
        # Report only the scanner's counters, not any image names or recognised words.
        counts=payload['last_result']['counts']
        if not s.text_types: state='off'
        elif not (s.basic_types and not s.classify and s.mode=='organise'): state='not_applicable'
        elif counts.get('ocr_unavailable'): state='unavailable'
        elif counts.get('ocr_failures'): state='some_failed'
        elif counts.get('ocr_checked'): state='read'
        elif counts.get('ocr_cached'): state='cached'
        elif counts.get('ocr_skipped_large') or counts.get('ocr_candidates'): state='not_read'
        elif result.cancelled: state='interrupted'
        elif 'ocr_candidates' in counts: state='no_candidates'
        else: state='not_recorded'
        payload['last_result']['text_reading_status']=state
        # Map internal reasons to fixed codes; never serialise free text, paths or OCR.
        why=Counter(); keep=Counter(); review=Counter()
        from .basic_types import BASIC as basic_stamp, OLD_BASIC
        for r in result.records:
            if r.suffix not in IMAGE_EXTS: continue
            if r.error: key='unreadable'
            elif r.override in CATEGORIES:
                key='manually_labelled'
                old=r.category if r.category in CATEGORIES else 'Other'
                review[(old+' -> '+r.override)]+=1
            elif r.reason=='Matches a copy you categorised':key='exact_copy_of_labelled_file'
            elif r.reason=='Copies have different manual labels':key='conflicting_manual_labels'
            elif r.reason=='Same image pixels as a labelled copy':key='verified_pixel_copy'
            elif r.reason=='Images with identical pixels have conflicting labels':key='conflicting_pixel_labels'
            elif r.reason=='Possible receipt photographed by a camera':key='possible_receipt_in_camera_photo'
            elif r.reason=='Camera exposure information and photographic detail':key='partial_camera_and_detail'
            elif r.reason in {'Receipt heading, billing fields and prices read from the image','Screen controls and a status or address bar read from the image','Aligned paragraphs read across a paper-like page'}:key='local_text_and_layout'
            elif r.class_version in (basic_stamp,*OLD_BASIC):
                key={'Photos':'camera_and_image_detail','Screenshots':'capture_and_layout','Documents':'page_layout'}.get(r.category,'insufficient_evidence')
            elif r.class_version:
                key=('text_or_layout_corroborated' if r.category_evidence.get('category') in CATEGORIES else
                     'model_unsure' if r.kind=='Needs review' else 'image_model')
            else:key='not_sorted'
            why[key]+=1
        for g in result.groups:
            reason=g.keeper_reason
            key=('protected' if g.keeper.is_ref else 'chosen_by_user' if g.keeper.user_kept_at else
                 'identical_bytes' if g.exact else 'capture_or_edit_metadata' if reason in
                 {'Editing metadata on another copy','Matching filename and capture time for the iPhone export'}
                 else 'unconfirmed' if reason in {'','Original could not be confirmed','Capture details differ; compare originals'}
                 else 'visual_or_filename_clue')
            keep[key]+=1
        payload['sorting']={'decision_counts':dict(why),'manual_labels_by_previous_type':dict(review),
                            'keeper_suggestions':dict(keep),'keeper_needs_review':sum(g.keeper_review for g in result.groups)}
    return 'PhotoSweep diagnostics\n'+json.dumps(payload,ensure_ascii=True,indent=2,sort_keys=True)
