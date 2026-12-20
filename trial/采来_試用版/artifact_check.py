from pathlib import Path
import json, zipfile
def find(root,item,revision):
    checked=0
    hits=set()
    failures=0
    for folder in [root/'Delivery',*(root.glob('Verification-*/Delivery'))]:
        for path in folder.glob('*.zip'):
            try:
                with zipfile.ZipFile(path) as z:
                    if 'design.json' not in z.namelist():continue
                    if z.getinfo('design.json').file_size>1000000:
                        failures+=1
                        continue
                    project=json.loads(z.read('design.json')).get('project')
                    checked+=1
                    if project==item+'-v'+str(revision):hits.add(path.name)
            except (OSError,zipfile.BadZipFile,ValueError,AttributeError,RuntimeError):failures+=1
    return dict(inspected=checked,exact_matches=len(hits),unreadable=failures)
if __name__=='__main__':print(find(Path(__file__).resolve().parent,'opaque16',3))
