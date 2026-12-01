import pymupdf as pdf

def demo_pdf():
    d=pdf.open()
    for title,desc in [
        ("QFN / exposed pad","16 contacts + exposed thermal pad"),
        ("BGA / missing ball","4 x 4 array; position B2 intentionally empty"),
        ("Connector / through holes","6 plated contacts + 2 mounting holes")]:
        p=d.new_page(width=550,height=416)
        p.insert_text((32,42),title,fontsize=22,color=(.06,.17,.22))
        p.insert_text((33,66),desc,fontsize=11)
        p.insert_text((33,91),"RECOMMENDED LAND PATTERN   /   TOP VIEW",fontsize=9)
        def rect(x,y,w,h):
            p.draw_rect(pdf.Rect(x-w/2,y-h/2,x+w/2,y+h/2),color=(0,0,0),width=.65)
        def circ(x,y,r):
            p.draw_circle((x,y),r,color=(0,0,0),width=.65)
        if len(d)==1:
            for i in range(4):
                v=151+i*24
                rect(v,123,12,32)
                rect(v,263,12,32)
                rect(117,v+6,32,12)
                rect(257,v+6,32,12)
            rect(187,193,78,78)
            rows=["Pitch            0.80","Contact     0.40 x 1.067","Exposed pad   2.60 x 2.60"]
        elif len(d)==2:
            for i in range(4):
                for j in range(4):
                    if (i,j)!=(1,1):circ(121+40*j,130+40*i,12)
            rows=["Pitch X / Y      1.00","Ball pad dia.    0.60","A1            top left"]
        else:
            for i in range(2):
                for j in range(3):
                    x,y=120+50*j,155+50*i
                    circ(x,y,16)
                    circ(x,y,8)
            for x in (74,266):circ(x,243,18)
            rows=["Pitch X / Y      2.50","Pad / drill   1.60 / 0.80","NPTH diameter    1.80"]
        rect(409,174,208,112)
        p.insert_text((318,142),"DIMENSIONS   /   mm",fontsize=11)
        for i,row in enumerate(rows):p.insert_text((317,163+i*19),row,fontsize=9,fontname="cour")
        # A long known length makes calibration easier.
        pitch=[30,40,20][len(d)-1]
        for x in (100,100+4*pitch):
            p.draw_line((x,300),(x,320),width=.65)
        p.draw_line((100,310),(100+4*pitch,310),width=.65)
        p.insert_text((111,333),"4.00 mm",fontsize=10)
        p.insert_text((32,388),"Pad Studio   /   Training drawing",fontsize=9,color=(.32,.37,.38))
    data=d.tobytes()
    d.close()
    return data
