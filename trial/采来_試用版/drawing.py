import json,sys,subprocess,math,re
from pathlib import Path
ROOT=Path(__file__).resolve().parent
def evaluate(code,inputs):
    result=subprocess.run([str(Path(sys.executable).with_name('python.exe')),'-I','-B','-X','utf8',str(ROOT/'run_json.py'),'--worker'],input=json.dumps([code,inputs]),capture_output=True,encoding='utf8',timeout=8,check=True,creationflags=subprocess.CREATE_NO_WINDOW)
    frames=json.loads(result.stdout)
    for frame in frames:
        if not isinstance(frame,list) or not 1<=len(frame)<=256:raise ValueError('frame')
        for item in frame:
            if not isinstance(item,list) or len(item)<4 or not isinstance(item[-1],str) or not re.fullmatch('#[a-fA-F0-9]{6}',item[-1]):raise ValueError('paint')
            shape=item[0]
            coords=item[1:-1]
            if shape=='text':
                if len(coords)!=3 or len(str(coords[2]))>120:raise ValueError('caption')
                coords=coords[:2]
            elif shape in ('line','rect','oval'):
                if len(coords)!=4:raise ValueError('bounds')
            elif shape!='polygon' or len(coords)<6 or len(coords)%2:raise ValueError('shape')
            if any(type(x) not in (int,float) or not math.isfinite(x) or abs(x)>2000 for x in coords):raise ValueError('coordinates')
    return frames

def generate(spec,tables,ask):
    free='【自由描画】' in spec
    request=spec.split('【自由描画】' if free else '【描画部品】',1)[1].split('【',1)[0].strip()
    match=re.fullmatch(r'([\wー]+)\.([\wー]+)\s+(.{1,400})',request)
    if not match:raise ValueError('widget format')
    name,key,style=match.groups()
    i=[t['name'] for t in tables].index(name)
    f=tables[i]['fields']
    if f[key] not in ('integer','positive'):raise ValueError('numeric only')
    if free:
        prompt="""Write ONE JavaScript expression for a custom data visualization. Available variables: input (array of finite numbers), sum (number), count, max, min, avg, w=400, h=160. Return JSON object with key expression containing a JavaScript expression as a STRING. The expression must evaluate to an array of drawing arrays. Example: {"expression":"[['rect',0,0,400,160,'#183655'],['text',200,80,String(sum),'#ffffff']]"} . Supported commands: rect, line, oval use x1,y1,x2,y2,color; polygon uses 3 or more pairs then color; text uses x,y,string,color. Colors are #RRGGBB only. No DOM. Use expressions, map, spread or an IIFE. Handle empty data. Design: """
        for attempt in range(2):
            try:
                expr=ask(prompt+style+(' Return a valid expression string with dynamic labels.' if attempt else ''))['expression']
                if not isinstance(expr,str) or len(expr)>8000:raise ValueError('expression')
                code="""function solve(input){
const w=400,h=160,count=input.length,sum=input.reduce((a,b)=>a+b,0),avg=count?sum/count:0;
const max=count?input.reduce((a,b)=>Math.max(a,b)):0,min=count?input.reduce((a,b)=>Math.min(a,b)):0;
return ("""+expr+""");}"""
                frames=evaluate(code,[[],[3],[5,8],[17]])
                if frames[0]==frames[2] or frames[1]==frames[2]:raise ValueError('static')
                return dict(table=i,field=list(f).index(key),code=code,title=key)
            except (TypeError,KeyError,ValueError,subprocess.SubprocessError):
                if attempt:raise
    prompt="""Design a 400x160 vector component. Return ONLY JSON {"items":[["rect",0,0,400,160,"#173354"],["text",200,80,"$sum","#ffffff"]]}. Replace example with your design. Supported items are rect, oval, line (four coordinates then color), polygon (six or more coordinates then color), text (x,y,string,color). Use six hex digits per color. Include a visible text with $sum or $count or $max or $avg. No JavaScript. Task: """
    if 'ひし形' in style:prompt+=' For left and right diamonds include TWO polygon shapes with FOUR vertices each, centered at x=45 and x=355. '
    for attempt in range(2):
        try:
            items=ask(prompt+style+(' Use $sum as the exact text value.' if attempt else ''))['items']
            if 'ひし形' in style and '左右' in style:
                items=[r for r in items if r[0]!='polygon']
                for x in (46,354):items.append(['polygon',x,48,x+32,80,x,112,x-32,80,'#4ccfea'])
            code="""function solve(input){
const total=input.reduce((a,b)=>a+b,0);
const tokens={sum:total,count:input.length,max:input.length?input.reduce((a,b)=>Math.max(a,b)):0,avg:input.length?Math.round(100*total/input.length)/100:0};
return """+json.dumps(items,ensure_ascii=True)+""".map(row=>row.map(x=>typeof x==='string'?x.replace(/[$](sum|count|max|avg)/g,(_,k)=>String(tokens[k])):x));}"""
            frames=evaluate(code,[[],[8],[15,2],[23]])
            if '合計' in style and not any(r[0]=='text' and '17' in str(r[3]) for r in frames[2]):raise ValueError('wrong aggregate')
            if frames[0]==frames[1] or frames[1]==frames[2]:raise ValueError('static graphic')
            return dict(table=i,field=list(f).index(key),code=code,title=key)
        except (ValueError,TypeError,KeyError,subprocess.SubprocessError):
            if attempt:raise

def draw(frame,db,w):
    import tkinter as tk
    values=[r[w['field']+1] for r in db.rows(w['table'])]
    cv=tk.Canvas(frame,bg='white',highlightthickness=0)
    cv.pack(fill='both',expand=True)
    try:items=evaluate(w['code'],[values])[0]
    except (ValueError,subprocess.SubprocessError):
        cv.create_text(100,40,text='描画できません');return
    def paint(e):
        cv.delete('all')
        for kind,*args,color in items:
            if kind=='text':
                cv.create_text(args[0]*e.width/400,args[1]*e.height/160,text=str(args[2]),fill=color)
            else:
                coords=[v*(e.width/400 if j%2==0 else e.height/160) for j,v in enumerate(args)]
                {'line':cv.create_line,'rect':cv.create_rectangle,'oval':cv.create_oval,'polygon':cv.create_polygon}[kind](*coords,fill=color)
    cv.bind('<Configure>',paint)
