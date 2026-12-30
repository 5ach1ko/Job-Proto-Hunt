import csv, re, os, json, urllib.request, urllib.error
from pathlib import Path
from collections import defaultdict

ROOT = Path(__file__).resolve().parent
areas = defaultdict(set)
codes = defaultdict(set)
with (ROOT/'postcodes.csv').open(encoding='utf-8-sig',newline='') as f:
    for r in csv.DictReader(f):
        if r['state']=='VIC':
            town=r['locality'].strip().title()
            areas[town].add(r['sa4name'])
            codes[r['postcode']].add(town)

def locate(job, company=''):
    def clean(s):
        return re.sub(r'\s+', ' ', s.strip().lower())
    def vic(s):
        return bool(re.search(r'\bvic\b|\bvictoria\b(?!\s+(street|st|road|rd|park|ave|parade|pde)\b)|\bmelbourne\b',s))
    def outside(s):
        return re.search(r'\b(nsw|qld|wa|act|sa|nt|tas|new south wales|queensland|south australia|western australia|tasmania|sydney|brisbane|perth|adelaide|canberra|darwin|hobart)\b',s)
    def foreign(s):
        if re.search(r'(?:^|[^a-z])u\.s\.(?:a\.?)?(?![a-z])',s):
            return True
        if re.search(
            r'\b(?:overseas|abroad|offshore|'
            r'new zealand|nz|aotearoa|canada|united states(?: of america)?|usa|us|'
            r'united kingdom|uk|england|scotland|(?<!new south )wales|ireland|'
            r'europe|asia|africa|middle east|'
            r'florida|california|texas|new york(?: city)?|virginia|washington|oregon|illinois|'
            r'massachusetts|colorado|arizona|georgia|north carolina|south carolina|michigan|ohio|'
            r'pennsylvania|new jersey|maryland|minnesota|wisconsin|tennessee|missouri|indiana|utah|'
            r'nevada|kentucky|oklahoma|iowa|arkansas|mississippi|kansas|new mexico|nebraska|idaho|'
            r'hawaii|maine|new hampshire|rhode island|montana|delaware|south dakota|north dakota|'
            r'alaska|vermont|wyoming|west virginia|british columbia|ontario|alberta|quebec|manitoba|'
            r'saskatchewan|nova scotia|new brunswick|newfoundland|yukon|nunavut|prince edward island|'
            r'fl|bc|london|toronto|vancouver|auckland|wellington|los angeles|san francisco|chicago|'
            r'boston|seattle|miami|dublin|berlin|paris|tokyo|seoul|beijing|shanghai|mumbai|bangalore|'
            r'hyderabad|delhi|manila|kuala lumpur|jakarta|bangkok|hanoi|ho chi minh|dubai|abu dhabi|'
            r'tel aviv|cape town|johannesburg|sao paulo|mexico city|buenos aires|santiago|lima|bogota|'
            r'india|pakistan|bangladesh|sri lanka|china|hong kong|taiwan|japan|south korea|korea|'
            r'singapore|malaysia|indonesia|philippines|thailand|vietnam|uae|united arab emirates|'
            r'saudi arabia|israel|turkey|south africa|nigeria|kenya|egypt|brazil|mexico|argentina|'
            r'chile|colombia|peru|france|germany|spain|italy|netherlands|belgium|switzerland|sweden|'
            r'norway|denmark|finland|poland|portugal|greece)\b',s):
            return True
        return 'remote' in s and bool(re.search(r'\b(?:international|global)\b',s))
    def melbourne_option(s):
        if not re.search(r'\bmelbourne\b',s):
            return False
        for part in re.split(r'\s+(?:or|and)\s+|[/;|]',s):
            if re.search(r'\bmelbourne\b',part) and not foreign(part):
                return True
        return False
    def vic_option(s):
        if re.search(r'\bvic\b',s):
            return True
        if re.search(r'\bvictoria\b(?!\s+(street|st|road|rd|park|ave|parade|pde)\b)',s):
            if re.search(r'\baustralia\b|\bmelbourne\b',s):
                return True
        return melbourne_option(s)
    def towns(s):
        s=re.sub(r'\b(hybrid|on[- ]?site|remote|australia|vic|victoria|greater melbourne|cbd)\b|\d{4}',',',s)
        found=[]
        for p in re.split(r'[,/;|()–]| - | or | and ',s):
            if (t:=p.strip(' -').title()) in areas and t!='Melbourne':
                found.append(t)
            elif (t:=re.sub(r'\bmelbourne\b','',p).strip(' -').title()) in areas:
                found.append(t)
        return found
    j,c=clean(job),clean(company)
    remote_aus='remote' in j and bool(re.search(r'\baustralia\b',j))
    if foreign(j) and not vic_option(j) and not remote_aus:
        return 'Skip','Overseas job'
    if 'remote' in j and outside(j) and 'melbourne' not in j and not vic(j):
        return 'Skip','Remote location restricted'
    if outside(j) and not vic(j):
        return 'Skip','Interstate job'
    if 'remote' in j and re.search(r'\b(australia|australia-wide|anywhere in australia)\b',j) and not vic(j):
        return 'Keep','Remote in Australia'
    names=towns(j)
    pc=re.search(r'\b(3\d{3}|8\d{3})\b',j)
    if not names and pc and not re.search('[a-z]',re.sub(
            r'\b(vic|victoria|australia|greater melbourne|melbourne|cbd|remote|hybrid|on[- ]?site)\b','',j)):
        names=sorted(codes.get(pc[1],[]))
    metro=[t for t in names if any(a.startswith('Melbourne -') or a=='Mornington Peninsula' for a in areas[t])]
    if metro:
        return 'Keep',('Possible suburb ' if len(metro)>1 else '')+' / '.join(metro)
    if melbourne_option(j):
        return 'Keep','Melbourne CBD' if 'cbd' in j else 'Melbourne · Suburb not specified'
    if names:
        return 'Skip','Outside Greater Melbourne · '+names[0]
    if 'melbourne' in j:
        return 'Keep','Melbourne CBD' if 'cbd' in j else 'Melbourne · Suburb not specified'
    if 'remote' in j and vic(j):
        return 'Keep','Remote in Victoria'
    if not foreign(c) and (vic(c) or (not outside(c) and towns(c))):
        return 'Keep','Location unclear · Victorian company address'
    return 'Skip','Location unclear · Victorian address unverified'

class ApiError(Exception): pass
def api(key,path,data=None):
    if not key.strip():
        raise ApiError('Enter a DeepSeek API key locally.')
    if not re.fullmatch(r'[\x21-\x7e]+',key):
        raise ApiError('Remove spaces or line breaks from the key.')
    req=urllib.request.Request('https://api.deepseek.com/'+path,
        data=json.dumps(data).encode() if data else None,
        headers={'Authorization':'Bearer '+key,'Content-Type':'application/json'})
    try:
        with urllib.request.urlopen(req,timeout=150 if data else 12) as response:
            return json.load(response)
    except urllib.error.HTTPError as e:
        e.close()
        reason={401:'Invalid or revoked key',402:'Balance exhausted. Check your account',403:'Access denied',
            429:'Rate limited. Try again later',503:'Service busy'}.get(e.code,'Request failed. Check model and service status')
        raise ApiError(f'HTTP {e.code} · {reason}') from None
    except ValueError:
        raise ApiError('DeepSeek Invalid JSON. Check your network or proxy.') from None
    except OSError:
        raise ApiError('Connection failed or timed out. Check network. Paid requests are not retried automatically.') from None

def check(key):
    b=api(key,'user/balance')
    if not isinstance(b,dict) or type(b.get('is_available')) is not bool:
        raise ApiError('Invalid balance response. AI tasks paused.')
    if not b['is_available']:
        raise ApiError('DeepSeek Insufficient funds. AI tasks paused.')
    return 'Balance verified  '+'   '.join(str(i.get('total_balance',''))+' '+str(i.get('currency','')) for i in b.get('balance_infos',[]) if isinstance(i,dict))

def review(key):
    status=check(key)
    prompt=(ROOT/'REVIEW.md').read_text(encoding='utf-8-sig')
    res=api(key,'chat/completions',dict(model=os.getenv('DEEPSEEK_MODEL','deepseek-flash'),
        messages=[dict(role='user',content=prompt)],max_tokens=8192,
        thinking={'type':'disabled'}))
    if isinstance(res,dict) and res.get('error'):
        raise ApiError('DeepSeek API error. Check model and service status.')
    try:
        choice=res['choices'][0]
        reason=choice['finish_reason']
        msg=choice.get('message',{}).get('content')
    except (KeyError,TypeError,IndexError,AttributeError):
        raise ApiError('Invalid review response. Check choices, message and finish_reason.') from None
    if reason=='content_filter':
        raise ApiError('Review filtered. Check REVIEW.md.')
    if reason not in ('stop','length'):
        raise ApiError(f'Review ended unexpectedly (finish_reason={str(reason)[:40]}), Check service status.')
    if not isinstance(msg,str) or not msg.strip():
        if reason=='length':
            raise ApiError('Output limit reached without text. Shorten REVIEW.md.')
        raise ApiError('Model stopped without text. Check model settings.')
    from datetime import datetime
    suffix='.partial.md' if reason=='length' else '.md'
    path=ROOT/(datetime.now().strftime('review-%Y%m%d-%H%M%S-%f')+suffix)
    path.write_text(msg,encoding='utf-8')
    if reason=='length':
        raise ApiError(f'Output limit reached. Partial review saved to {path.name}.Shorten the review request.')
    return status+'  ·  Saved '+path.name
