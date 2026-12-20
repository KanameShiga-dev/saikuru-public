import re,tkinter as tk
def generate(tables,spec,ask):
    candidates=[(i,j,k) for i,t in enumerate(tables) for j,(k,v) in enumerate(t['fields'].items()) if v in ('integer','positive')]
    choice=next((x for x in candidates if x[2] in spec),None)
    if not choice:raise ValueError('独自部品の集計対象の数値項目を指定してください')
    i,j,k=choice
    goal=re.search(r'目標\s*([1-9][0-9]{0,12})',spec)
    pref=[x for x in ('円形','棒','合計','平均','最大','赤色','緑色','青色') if x in spec]
    w=ask('Design a custom KPI widget. Return JSON only: shape (ring or bar), metric (sum or max or mean), fill (hex #RRGGBB), track (hex #RRGGBB), font (integer 11 to 24). User preferences: '+str(pref))
    if w['shape'] not in ('ring','bar') or w['metric'] not in ('sum','max','mean') or not all(re.fullmatch('#[0-9a-fA-F]{6}',w[x]) for x in ('fill','track')):raise ValueError('widget')
    for label,kind,val in [('円形','shape','ring'),('棒','shape','bar'),('合計','metric','sum'),('最大','metric','max'),('平均','metric','mean')]:
        if label in pref:w[kind]=val
    return dict(table=i,field=j,title=k,shape=w['shape'],metric=w['metric'],fill=w['fill'],track=w['track'],font=max(11,min(24,int(w['font']))),goal=int(goal[1]) if goal else 100)

def value(db,w):
    items=[row[w['field']+1] for row in db.rows(w['table'])]
    if not items:return 0
    if w['metric']=='max':return max(items)
    return round(sum(items)/len(items),2) if w['metric']=='mean' else sum(items)

def draw(frame,db,w):
    amount=value(db,w)
    fraction=min(1,max(0,amount/w['goal']))
    cv=tk.Canvas(frame,bg='white',highlightthickness=0)
    cv.pack(fill='both',expand=True)
    def paint(e):
        cv.delete('all')
        width,height=e.width,e.height
        x=10
        if w['shape']=='ring':
            size=max(10,min(height-16,width//3))
            box=(8,8,8+size,8+size)
            cv.create_oval(*box,outline=w['track'],width=7)
            cv.create_arc(*box,start=90,extent=-359.99*fraction,style='arc',outline=w['fill'],width=7)
            x=size+24
        else:
            cv.create_rectangle(8,height-17,width-8,height-6,fill=w['track'],outline='')
            cv.create_rectangle(8,height-17,8+(width-16)*fraction,height-6,fill=w['fill'],outline='')
        label={'sum':'合計','mean':'平均','max':'最大'}[w['metric']]
        cv.create_text(x,15,text=w['title']+' '+label,anchor='w',fill='#23444c')
        cv.create_text(x,max(35,height//2),text=f"{amount:,} / {w['goal']:,}",anchor='w',font=('Yu Gothic UI',w['font'],'bold'),fill='#123943')
    cv.bind('<Configure>',paint)
