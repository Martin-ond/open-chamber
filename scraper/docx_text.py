"""Preserve Word list numbering as well as paragraph/table order."""
import re
from docx.oxml.ns import qn
from docx.oxml import OxmlElement, parse_xml
from docx.text.paragraph import Paragraph
from docx.table import Table
from docx.opc.constants import RELATIONSHIP_TYPE as RT


def lines(doc):
    notes={}
    for rel in doc.part.rels.values():
        if rel.reltype==RT.FOOTNOTES:
            root=parse_xml(rel.target_part.blob)
            notes={n.get(qn('w:id')):n for n in root.findall(qn('w:footnote'))
                   if n.get(qn('w:type'),'normal')=='normal'}
    referenced=[]

    def text(p):
        if not any(True for _ in p._p.iter(qn('w:footnoteReference'))):return p.text
        chunks=[]
        def visit(node):
            if node.tag in (qn('w:pPr'),qn('w:del')):return
            if node.tag==qn('w:t'):chunks.append(node.text or '')
            elif node.tag==qn('w:tab'):chunks.append('\t')
            elif node.tag in (qn('w:br'),qn('w:cr')):chunks.append('\n')
            elif node.tag==qn('w:footnoteReference'):
                identity=node.get(qn('w:id'))
                if identity not in notes:raise ValueError('Missing DOCX footnote '+str(identity))
                if identity not in referenced:referenced.append(identity)
                chunks.append('[poznámka pod čarou '+identity+']')
            else:
                for child in node:visit(child)
        visit(p._p)
        return ''.join(chunks)
    try:numbering=doc.part.numbering_part.element
    except (KeyError,NotImplementedError):numbering=OxmlElement('w:numbering')
    abstracts={x.get(qn('w:abstractNumId')):x for x in numbering.findall(qn('w:abstractNum'))}
    nums={x.get(qn('w:numId')):x for x in numbering.findall(qn('w:num'))}
    counts={}

    def value(node,name,default=None):
        child=node.find(qn('w:'+name)) if node is not None else None
        return child.get(qn('w:val')) if child is not None else default

    def paragraph(p):
        content=text(p)
        properties=p._p.pPr
        np=properties.numPr if properties is not None else None
        style=p.style
        while np is None and style is not None:
            properties=style.element.pPr
            np=properties.numPr if properties is not None else None
            style=style.base_style
        if np is None or not content.strip():return content
        nid=value(np,'numId','0');level=int(value(np,'ilvl','0'))
        if nid=='0' or nid not in nums:return content
        num=nums[nid];abstract=abstracts.get(value(num,'abstractNumId'))
        if abstract is None:return content
        lvl=next((x for x in abstract.findall(qn('w:lvl')) if int(x.get(qn('w:ilvl')))==level),None)
        override=next((x for x in num.findall(qn('w:lvlOverride')) if int(x.get(qn('w:ilvl')))==level),None)
        if override is not None and override.find(qn('w:lvl')) is not None:lvl=override.find(qn('w:lvl'))
        fmt=value(lvl,'numFmt');template=value(lvl,'lvlText','')
        if fmt=='bullet':return '• '+content
        # Unsupported numbering remains text; never invent Arabic numbering.
        if fmt!='decimal':return content
        start=int(value(override,'startOverride',value(lvl,'start','1')))
        counts[(nid,level)]=counts.get((nid,level),start-1)+1
        for key in list(counts):
            if key[0]==nid and key[1]>level:del counts[key]
        prefix=re.sub(r'%(\d+)',lambda m:str(counts.get((nid,int(m[1])-1),1)),template)
        return prefix+' '+content

    result=[]
    def blocks(container):
        for child in container.iterchildren():
            if child.tag==qn('w:p'):result.append(paragraph(Paragraph(child,doc)))
            elif child.tag==qn('w:tbl'):
                for row in Table(child,doc).rows:
                    result.append(' '.join(paragraph(p) for cell in row.cells for p in cell.paragraphs))
            elif child.tag==qn('w:sdt'):
                content=child.find(qn('w:sdtContent'))
                if content is not None:blocks(content)
    blocks(doc.element.body)
    if notes:
        result.append('Poznámky pod čarou (identifikátory dle originálu):')
        # Referenced notes first; retain any real unreferenced note as well.
        for identity in referenced+[n for n in notes if n not in referenced]:
            result.append('[poznámka pod čarou '+identity+']')
            blocks(notes[identity])
    return result
