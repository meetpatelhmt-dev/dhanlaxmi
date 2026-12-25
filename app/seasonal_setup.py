"""Conservative suggestions from saved item labels; never an inventory reader."""
import re
from decimal import Decimal

WEIGHT=re.compile(r'(\d+(?:\.\d+)?)\s*(kilograms?|kgs?|grams?|gms?|g)(?=\b|[x×]\s*\d)',re.I)
PACK_GROUP=re.compile(r'\(\s*(?:\d+(?:\.\d+)?\s*[x×]\s*\d+(?:\.\d+)?\s*(?:kgs?|gms?|g)|\d+(?:\.\d+)?\s*(?:kgs?|gms?|g)\s*[x×]\s*\d+)\s*\)',re.I)
def normalized(s):return ' '.join(s.casefold().split())
def weights(name):
    return {Decimal(n)/(1000 if u.casefold().startswith('g') else 1) for n,u in WEIGHT.findall(name)}
def source_mode(unit):
    u=normalized(unit)
    return 'packet' if u in ('packet','packets','pkt','pkts') else 'kg' if u in ('kg','kgs','kilogram','kilograms') else 'g' if u in ('g','gm','gms','gram','grams') else 'factor'
def bulk_seed(label,unit):
    if source_mode(unit)!='kg':return False
    if normalized(label) in ["wheat 303 row seeds","gram seeds","veg.chilli yogi gold","veg.watermelon seeds vs-405","veg.water melon seeds vs 435","soyabena seeds f/s rvjm-201135"]:return True
    return bool(re.search(r'\b(raw|clean|loose|remnant|remnants|reminent|reminant)\b',label,re.I))

def single_bag(label,unit):
    if normalized(unit) not in ('bag','bags'):return False
    if re.search(r'\b(raw|clean|loose|remnant|reminent)\b|\d\s*[xX*]\s*\d',label,re.I):return False
    if normalized(label)=='soyabean kds-726(phule sangam)t/f 30kgs':return True
    return normalized(label).startswith('wheat ') and weights(label) in ({Decimal(20)},{Decimal(40)}) and len(normalized(label).split())>=3

CONFIRMED_PACKS={
 'milky hybrid 3kgs.':('Milky Hybrid','Animal Feed','3'),
 'ssg 19d19 5kg.':('SSG 19D19','Animal Feed','5'),
 'cotton dhanvarsha bgii(25d39 bgii) rib 475gm':('Cotton Dhanvarsha BGII (25D39)','Cotton','0.475'),
 'gram seeds phule vikram t/f 10kg':('Gram Seeds Phule Vikram T/F','Gram','10'),
 'gram seeds phule vikram cf/ii (5x10kg)':('Gram Seeds Phule Vikram CF/II','Gram','10'),
 'merigold seeds 10mg':('Marigold Seeds','Marigold','0.010'),
}
HELD={'hy.okra 64d39 dv':'Skipped by owner pending packet weight.'}

def confirmed_pack(label,unit):
    if source_mode(unit)!='packet':return None
    if normalized(label) in CONFIRMED_PACKS:return CONFIRMED_PACKS[normalized(label)]
    if re.search(r'\bkalyani\s*-?\s*2121\b',label,re.I):
        sizes=weights(label)
        if len(sizes)==1 and next(iter(sizes)) in (Decimal('0.01'),Decimal('0.10'),Decimal('0.25')):
            return ('Okra Kalyani-2121','Okra',str(next(iter(sizes))))
    return None

def pack_match(product,pack):
    name,crop,size=pack
    if Decimal(product['packing'])!=Decimal(size):return False
    if name=='Okra Kalyani-2121':
        token=re.sub('[^a-z0-9]','',normalized(product['name']))
        return token in ('kalyani2121','okrakalyani2121') and normalized(product['crop']) in ('okra','bhindi','lady finger','vegetable','vegetables')
    return normalized(product['name'])==normalized(name) and normalized(product['crop'])==normalized(crop)

def suggest(item,products):
    label=item['item']
    pack=confirmed_pack(label,item['unit'])
    if pack:
        name,crop,size=pack
        matches=[p for p in products if pack_match(p,pack)]
        note='Confirmed packet weight and separate product identity.'
        if normalized(label)=='merigold seeds 10mg':note='Owner confirmed 10 g per packet. Original Tally label says 10mg.'
        return dict(lines=item.get('lines',0),item=label,unit=item['unit'],revision=item.get('revision',0),
                    name=name,crop=crop,packing=size,product=matches[0]['id'] if len(matches)==1 else 0,
                    mode='packet',factor='1',single_bag=False,ready=len(matches)<=1,note=note)
    if normalized(label) in HELD:
        return dict(lines=item.get('lines',0),item=label,unit=item['unit'],revision=item.get('revision',0),
                    name=label,crop='Okra',packing='',product=0,mode='packet',factor='1',single_bag=False,
                    ready=False,held=True,note=HELD[normalized(label)])
    label=item['item'];found=weights(label);packing=str(next(iter(found))) if len(found)==1 and next(iter(found))>0 else ''
    name=WEIGHT.sub('',PACK_GROUP.sub('',label))
    name=re.sub(r'\(\s*\)','',name);name=' '.join(name.split()).strip(' .-')
    crop=''
    for pattern,value in [(r'\bmaize\b','Maize'),(r'\bcotton\b','Cotton'),(r'\b(?:bajara|bajra)\b','Bajra'),(r'\b(?:peddy|paddy)\b','Paddy'),(r'\bwheat\b','Wheat'),(r'\b(?:soyabean|soybean)\b','Soybean'),(r'\bgreen\s+gram\b','Green Gram'),(r'\bblack\s+gram\b','Black Gram'),(r'\bredgram\b','Redgram'),(r'\bgram\b','Gram'),(r'\bchilli\b','Chilli'),(r'\bokra\b','Okra'),(r'\bcastor\b','Castor'),(r'\b(?:coriender|coriander)\b','Coriander'),(r'\bcumin\b','Cumin'),(r'\bmustard\b','Mustard'),(r'\bjowar\b','Jowar'),(r'\bsesame\b','Sesame'),(r'\bgreen\s+pea\b','Green Pea')]:
        if re.search(pattern,label,re.I):crop=value;break
    if not crop:
        for pattern,value in [(r'\bonion\b','Onion'),(r'\bv(?:guar|gwar)\b','Guar'),(r'\btur\b','Redgram'),(r'\b(?:merigold|marigold)\b','Marigold')]:
            if re.search(pattern,label,re.I):crop=value;break
    matches=[]
    if packing:
        for p in products:
            if Decimal(p['packing'])!=Decimal(packing):continue
            pn=normalized(p['name'])
            if pn==normalized(name) or (crop and normalized(p['crop'])==normalized(crop) and re.search(r'(?<!\w)'+re.escape(pn)+r'(?!\w)',normalized(name))):matches.append(p)
    reason=[]
    compact=lambda v:re.sub(r'[^a-z0-9]+','',normalized(v))
    if packing and crop:
        for p in products:
            if Decimal(p['packing'])!=Decimal(packing) or p in matches:continue
            if normalized(p['crop'])!=normalized(crop):continue
            if compact(name) in (compact(p['name']),compact(crop+p['name'])):
                matches.append(p)
    if re.search(r'\bkalyani\s*-?\s*2121\b',label,re.I) and not matches:
        reason.append('Check existing Kalyani-2121 packing before creating a new product.')
    # A printed variety code can identify an existing named pack even with a different alias.
    codes=lambda s:set(re.findall(r'(?<![a-z0-9])zch[ -]?(\d{3,5})(?!\d)',s.lower()))
    if packing and codes(label):
        for p in products:
            if (codes(p['name'])==codes(label) and len(codes(label))==1 and
                normalized(p['crop'])==normalized(crop) and Decimal(p['packing'])==Decimal(packing) and p not in matches):
                matches.append(p)
    if re.search(r'\b(?:raw|loose|clean|reminent|remnant)\b',label,re.I):
        reason.append('Bulk stock. Verify saleable packing before inclusion.')
    if not matches and crop and any(len(t)>5 and t not in ('hybrid','research','certified','variety','hybrids') and t in normalized(label) for p in products
          if normalized(p['crop'])==normalized(crop) for t in normalized(p['name']).split() if t.isalpha() and t!=normalized(crop)):
        reason.append('Similar product name. Check variety code before creating a product.')
    if not packing:reason.append('Confirm one packet weight; source label is missing or ambiguous.')
    if not crop and not matches:reason.append('Confirm crop.')
    if len(matches)>1:reason.append('Several existing products match; choose one.')
    mode=source_mode(item['unit'])
    one=single_bag(label,item['unit'])
    if mode=='factor' and not one:reason.append('Confirm packets per source unit; no bag conversion is assumed.')
    return dict(lines=item.get("lines",0),item=label,unit=item['unit'],revision=item.get('revision',0),name=name or label,crop=crop,packing=packing,product=matches[0]['id'] if len(matches)==1 else 0,mode=mode,single_bag=one,factor='' if mode=='factor' and not one else '1',ready=not reason,note=' '.join(reason) or ('One labelled bag counts as one packet.' if one else '') or 'Suggested from saved item label; review before saving.')

def suggestions(unmapped,products,mappings):
    existing={(m['item'],m['unit']) for m in mappings}
    rows=[suggest(i,products) for i in unmapped if (normalized(i['item']),normalized(i['unit'])) not in existing]
    return sorted(rows,key=lambda x:(not x['ready'],-x['lines'],x['item']))
