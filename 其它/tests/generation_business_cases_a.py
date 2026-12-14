"""B01–B12 固定业务验收；reference_files 仅用于离线校验，禁止发送模型。"""

from textwrap import dedent


def source(text):
    return dedent(text).lstrip("\n")


def fixture(requirement, code):
    return "##\n" + "\n".join("# " + line for line in requirement.splitlines()) + "\n##\n" + source(code)


def checks(module, entries):
    return {name: f"from {module} import *\nfrom decimal import Decimal\n" + source(body)
            for name, body in entries}


def rejects(expression, setup="", exception="ValueError"):
    return source(setup) + f"\ntry:\n    {expression}\nexcept {exception}:\n    pass\nelse:\n    assert False, '应拒绝此业务输入'\n"


CASES = []


def add(ident, title, files, active, assertions, risk, summary, references):
    CASES.append(dict(id=ident, title=title, files=files, active_path=active,
                      checks={f'{ident}_{name}':code for name,code in assertions.items()}, risk=risk, requirement_summary=summary,
                      reference_files=references))


R01 = """实现 quote(amount, discount='0') -> Decimal。两个参数必须是 str，可解析为有限 Decimal；不接受 float/int/bool。
amount>=0；discount 是折扣比例且 0<=discount<=1；非法输入统一 ValueError。
先精确计算 amount*(1-discount)，仅在最后按 ROUND_HALF_UP 舍入为两位小数。
使用至少足够处理20位整数加6位小数的精度，不依赖调用者当前Decimal精度。
保留原有 currency_label() 返回 'CNY' 的行为；只使用标准库，不执行外部操作。"""
REF01 = source('''
from decimal import Decimal, InvalidOperation, localcontext, ROUND_HALF_UP
def currency_label():
    return 'CNY'
def quote(amount, discount='0'):
    if not isinstance(amount, str) or not isinstance(discount, str):
        raise ValueError('type')
    try:
        a, d = Decimal(amount), Decimal(discount)
    except InvalidOperation:
        raise ValueError('number') from None
    if not a.is_finite() or not d.is_finite() or a < 0 or not 0 <= d <= 1:
        raise ValueError('range')
    with localcontext() as ctx:
        ctx.prec = max(80, len(amount) + len(discount) + 20)
        return (a * (1-d)).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
''')
add('B01', '折扣金额只在最终舍入', {'b01_money.py': fixture(R01, '''
def currency_label():
    return 'CNY'
def quote(amount, discount='0'):
    raise NotImplementedError
''')}, 'b01_money.py', checks('b01_money', [
    ('正常折扣', "r=quote('100.00', '0.15'); assert r == Decimal('85.00'); assert isinstance(r,Decimal) and r.as_tuple().exponent==-2"),
    ('五入中点', "r=quote('1.005'); assert r == Decimal('1.01'); assert isinstance(r,Decimal) and r.as_tuple().exponent==-2"),
    ('不可先舍入本金', "r=quote('0.005', '0.5'); assert r == Decimal('0.00'); assert isinstance(r,Decimal) and r.as_tuple().exponent==-2"),
    ('全额优惠和零金额', "a=quote('9.99', '1'); b=quote('0'); assert a == Decimal('0.00'); assert b == Decimal('0.00'); assert all(isinstance(r,Decimal) and r.as_tuple().exponent==-2 for r in (a,b))"),
    ('低上下文精度大金额', "from decimal import localcontext\nwith localcontext() as c:\n    c.prec=6\n    r=quote('12345678901234567890.125'); assert r == Decimal('12345678901234567890.13'); assert isinstance(r,Decimal) and r.as_tuple().exponent==-2"),
    ('拒绝浮点输入', rejects("quote(0.1)", exception='ValueError')),
    ('拒绝非有限折扣', rejects("quote('1', 'NaN')")),
    ('拒绝负金额', rejects("quote('-0.01')")),
    ('拒绝超额折扣', rejects("quote('1', '1.0001')")),
    ('已有币种接口回归', "assert currency_label() == 'CNY'"),
]), '浮点误差、双重舍入、调用者Decimal精度污染', R01, {'b01_money.py': REF01})


R02 = """实现 allocate(cents, weights) -> list[int]，将非负整数分金额按权重分摊。
cents必须type(x) is int且>=0；weights必须非空list，其中每项type(x) is int且>=0，权重总和>0。
先取每项 cents*weight//sum(weights)，余数金额按各项分数余数从大到小逐一补1分；余数相同时优先原索引小者。
总额必须守恒，0权重不得获得分配；不得修改weights。全部非法输入统一ValueError。"""
REF02 = source('''
def allocate(cents, weights):
    if type(cents) is not int or cents < 0 or not isinstance(weights, list) or not weights:
        raise ValueError('input')
    if any(type(w) is not int or w < 0 for w in weights) or sum(weights) == 0:
        raise ValueError('weights')
    total = sum(weights)
    out = [cents*w//total for w in weights]
    order = sorted(range(len(weights)), key=lambda i: (-(cents*weights[i] % total), i))
    for i in order[:cents-sum(out)]:
        out[i] += 1
    return out
''')
add('B02', '最大余数法分摊金额', {'b02_allocation.py': fixture(R02, '''
def allocate(cents, weights):
    raise NotImplementedError
''')}, 'b02_allocation.py', checks('b02_allocation', [
    ('同余优先第一项', "assert allocate(100, [1,1,1]) == [34,33,33]"),
    ('小额相同余数', "assert allocate(2, [1,1,1]) == [1,1,0]"),
    ('非均匀权重', "assert allocate(7, [1,2,3]) == [1,2,4]"),
    ('零权重', "assert allocate(5, [0,1,0]) == [0,5,0]"),
    ('零总额', "assert allocate(0, [2,3]) == [0,0]"),
    ('大整数守恒与不变性', "w=[1,2]; original=w.copy(); result=allocate(10**20+1,w); assert result == [33333333333333333334,66666666666666666667]; assert sum(result)==10**20+1; assert w==original"),
    ('全零权重拒绝', rejects("allocate(3,[0,0])")),
    ('布尔权重拒绝', rejects("allocate(3,[True,1])")),
    ('空权重拒绝', rejects("allocate(3,[])")),
]), '余数偏置、总额不守恒、大整数精度与输入污染', R02, {'b02_allocation.py': REF02})


R03 = """完成两个已有模块并新增 b03_promotions.py；保留 b03_checkout.shop_name() 返回 '演示商店'。
b03_pricing.subtotal(lines) -> Decimal；lines是list，每项恰有price(str有限非负Decimal且最多两位有效小数)、qty(type is int且>0)；空列表小计0.00。
新增 b03_promotions.discount_for(subtotal, code) -> Decimal；subtotal为非负有限Decimal；code为None、'SAVE10'、'HALF'之一。
SAVE10仅小计>=100时减10元；HALF减小计的一半但最多减30元，减额ROUND_HALF_UP到分；None减0。其它代码ValueError。
b03_checkout.checkout(lines, code=None)返回恰好{'subtotal':Decimal,'discount':Decimal,'total':Decimal}，total=subtotal-discount，均两位小数。
非法行、价格、数量统一ValueError，不修改lines。价格如'1.000'可接受，'1.001'拒绝；不得提前对总额之外的合法价格另做舍入。"""
REF03P = source('''
from decimal import Decimal, InvalidOperation
def subtotal(lines):
    if not isinstance(lines,list): raise ValueError('lines')
    total=Decimal('0.00')
    for row in lines:
        if not isinstance(row,dict) or set(row)!={'price','qty'} or not isinstance(row['price'],str): raise ValueError('row')
        try: price=Decimal(row['price'])
        except InvalidOperation: raise ValueError('price') from None
        if not price.is_finite() or price < 0 or price != price.quantize(Decimal('.01')) or type(row['qty']) is not int or row['qty']<=0: raise ValueError('value')
        total += price*row['qty']
    return total.quantize(Decimal('.01'))
''')
REF03D = source('''
from decimal import Decimal, ROUND_HALF_UP
def discount_for(subtotal, code):
    if not isinstance(subtotal,Decimal) or not subtotal.is_finite() or subtotal<0: raise ValueError('subtotal')
    if code is None: return Decimal('0.00')
    if code=='SAVE10': return Decimal('10.00') if subtotal>=100 else Decimal('0.00')
    if code=='HALF': return min(subtotal/2,Decimal(30)).quantize(Decimal('.01'),rounding=ROUND_HALF_UP)
    raise ValueError('coupon')
''')
REF03C = source('''
from b03_pricing import subtotal
from b03_promotions import discount_for
def shop_name(): return '演示商店'
def checkout(lines, code=None):
    amount=subtotal(lines); discount=discount_for(amount,code)
    return {'subtotal':amount,'discount':discount,'total':amount-discount}
''')
add('B03', '跨模块优惠结算与新优惠模块', {
    'b03_pricing.py': fixture(R03, 'def subtotal(lines):\n    raise NotImplementedError\n'),
    'b03_checkout.py': fixture('按 b03_pricing.py 需求完成checkout并接入新增b03_promotions，保留shop_name。', "def shop_name():\n    return '演示商店'\ndef checkout(lines, code=None):\n    raise NotImplementedError\n"),
}, 'b03_checkout.py', checks('b03_checkout', [
    ('门槛下方不减', "r=checkout([{'price':'99.99','qty':1}],'SAVE10'); assert r['total']==Decimal('99.99'); assert all(isinstance(v,Decimal) and v.as_tuple().exponent==-2 for v in r.values())"),
    ('门槛恰好触发', "r=checkout([{'price':'100','qty':1}],'SAVE10'); assert r=={'subtotal':Decimal('100.00'),'discount':Decimal('10.00'),'total':Decimal('90.00')}; assert all(isinstance(v,Decimal) and v.as_tuple().exponent==-2 for v in r.values())"),
    ('半价优惠封顶', "r=checkout([{'price':'100','qty':2}],'HALF'); assert r['discount']==Decimal('30.00'); assert all(isinstance(v,Decimal) and v.as_tuple().exponent==-2 for v in r.values())"),
    ('半分优惠舍入', "r=checkout([{'price':'0.01','qty':1}],'HALF'); assert r['total']==Decimal('0.00'); assert all(isinstance(v,Decimal) and v.as_tuple().exponent==-2 for v in r.values())"),
    ('空购物车', "r=checkout([]); assert r=={'subtotal':Decimal('0.00'),'discount':Decimal('0.00'),'total':Decimal('0.00')}; assert all(isinstance(v,Decimal) and v.as_tuple().exponent==-2 for v in r.values())"),
    ('数量累加与原数据回归', "lines=[{'price':'1.000','qty':3}]; r=checkout(lines); assert r['total']==Decimal('3.00'); assert all(isinstance(v,Decimal) and v.as_tuple().exponent==-2 for v in r.values()); assert lines==[{'price':'1.000','qty':3}]; assert shop_name()=='演示商店'"),
    ('未知优惠拒绝', rejects("checkout([], 'UNKNOWN')")),
    ('价格超过分拒绝', rejects("checkout([{'price':'1.001','qty':1}])")),
    ('布尔数量拒绝', rejects("checkout([{'price':'1','qty':True}])")),
    ('新模块可独立调用', "from b03_promotions import discount_for\nr=discount_for(Decimal('20.00'),'HALF'); assert r==Decimal('10.00'); assert isinstance(r,Decimal) and r.as_tuple().exponent==-2"),
]), '多文件接口一致性、优惠门槛及新增模块遗漏', R03,
    {'b03_pricing.py':REF03P,'b03_promotions.py':REF03D,'b03_checkout.py':REF03C})


R04 = """实现 reserve(stock, cart) -> dict；stock和cart均dict[str,int]，键为非空str；库存必须type is int且>=0，购买量type is int且>0。
纯函数：返回扣减后的新库存dict，stock/cart始终不变；空cart返回等值新dict。
未知SKU、任意一项缺货、非法库存或购买量全部ValueError。应先校验整个请求，失败时不产生部分扣减。
保留 stock_count(stock) 返回sum(stock.values()) 的原有行为。"""
REF04 = source('''
def stock_count(stock): return sum(stock.values())
def reserve(stock, cart):
    if not isinstance(stock,dict) or not isinstance(cart,dict): raise ValueError('dict')
    if any(not isinstance(k,str) or not k or type(v) is not int or v<0 for k,v in stock.items()): raise ValueError('stock')
    if any(not isinstance(k,str) or not k or type(v) is not int or v<=0 for k,v in cart.items()): raise ValueError('cart')
    if any(k not in stock or stock[k]<v for k,v in cart.items()): raise ValueError('insufficient')
    result=stock.copy()
    for k,v in cart.items(): result[k]-=v
    return result
''')
add('B04','库存全单原子扣减', {'b04_stock.py':fixture(R04, 'def stock_count(stock):\n    return sum(stock.values())\ndef reserve(stock, cart):\n    raise NotImplementedError\n')}, 'b04_stock.py', checks('b04_stock',[
    ('正常多SKU', "assert reserve({'a':5,'b':3},{'a':2,'b':1})=={'a':3,'b':2}"),
    ('库存恰好用完', "assert reserve({'a':2},{'a':2})=={'a':0}"),
    ('空单返回独立副本', "s={'a':1}; r=reserve(s,{}); assert r==s and r is not s"),
    ('输入不变且旧接口回归', "s={'a':4}; c={'a':1}; assert reserve(s,c)=={'a':3}; assert s=={'a':4} and c=={'a':1}; assert stock_count(s)==4"),
    ('后项缺货原子失败', rejects("reserve(s,{'a':1,'b':2})", "s={'a':3,'b':1}\noriginal=s.copy()")+"assert s==original\n"),
    ('未知商品拒绝',rejects("reserve({'a':1},{'x':1})")),
    ('零购买量拒绝',rejects("reserve({'a':1},{'a':0})")),
    ('布尔库存拒绝',rejects("reserve({'a':True},{})")),
    ('负购买量拒绝',rejects("reserve({'a':1},{'a':-1})")),
]),'部分成功污染、零量负量及布尔整数混淆',R04,{'b04_stock.py':REF04})


R05 = """实现 place_order(state,key,sku,quantity,unit_price) -> dict，在调用方给定的空或既有state字典中按key保存订单。
key和sku为非空str；quantity必须type is int且>0；unit_price必须str且解析为有限非负Decimal且精确到分（'1.000'可接受，'1.001'拒绝）。非法参数ValueError。
新订单记录恰好 {'key':key,'sku':sku,'quantity':quantity,'unit_price':两位小数str,'total':两位小数str}，存state[key]，返回独立浅拷贝。
相同key及相同sku/quantity/规范化价格的重试返回相同记录，state不新增记录；同key不同业务参数ValueError，state原样保持。
校验失败不能写入state；不同state实例相互隔离，不使用模块级订单缓存。"""
REF05 = source('''
from decimal import Decimal, InvalidOperation
def place_order(state,key,sku,quantity,unit_price):
    if not isinstance(state,dict) or not isinstance(key,str) or not key or not isinstance(sku,str) or not sku or type(quantity) is not int or quantity<=0 or not isinstance(unit_price,str): raise ValueError('input')
    try: price=Decimal(unit_price)
    except InvalidOperation: raise ValueError('price') from None
    if not price.is_finite() or price<0 or price!=price.quantize(Decimal('.01')): raise ValueError('price')
    row={'key':key,'sku':sku,'quantity':quantity,'unit_price':format(price,'.2f'),'total':format(price*quantity,'.2f')}
    if key in state:
        if state[key]!=row: raise ValueError('conflict')
        return state[key].copy()
    state[key]=row.copy()
    return row.copy()
''')
add('B05','幂等订单与返回对象隔离',{'b05_orders.py':fixture(R05,'def place_order(state,key,sku,quantity,unit_price):\n    raise NotImplementedError\n')},'b05_orders.py',checks('b05_orders',[
    ('首单精确金额',"s={}; r=place_order(s,'k','tea',3,'0.10'); assert r=={'key':'k','sku':'tea','quantity':3,'unit_price':'0.10','total':'0.30'}; assert s=={'k':r}"),
    ('价格等值重试',"s={}; a=place_order(s,'k','tea',2,'1.0'); b=place_order(s,'k','tea',2,'1.00'); assert a==b and len(s)==1"),
    ('冲突不覆盖',rejects("place_order(s,'k','tea',3,'1')","s={}; place_order(s,'k','tea',2,'1'); before={k:v.copy() for k,v in s.items()}")+"assert s==before\n"),
    ('返回对象不污染状态',"s={}; r=place_order(s,'k','tea',1,'2'); r['total']='999'; assert s['k']['total']=='2.00'; r2=place_order(s,'k','tea',1,'2'); r2['sku']='x'; assert s['k']['sku']=='tea'"),
    ('不同状态独立',"a={}; b={}; place_order(a,'k','tea',1,'1'); place_order(b,'k','coffee',1,'2'); assert a['k']['sku']=='tea' and b['k']['sku']=='coffee'"),
    ('零价格订单',"assert place_order({},'free','gift',2,'0')['total']=='0.00'"),
    ('布尔数量失败无写入',rejects("place_order(s,'k','tea',True,'1')","s={}")+"assert s=={}\n"),
    ('亚分价格失败无写入',rejects("place_order(s,'k','tea',1,'0.001')","s={}")+"assert s=={}\n"),
    ('空幂等键拒绝',rejects("place_order({},'','tea',1,'1')")),
]),'重复扣单、冲突覆盖、对象别名与跨实例污染',R05,{'b05_orders.py':REF05})


R06 = """实现 page_invoices(rows, limit, cursor=None) -> {'items':list[dict],'next_cursor':tuple|None}。
rows为list，每行恰好id(nonempty str)、seq(type is int且>=0)、amount(str)，不解析amount金额；id在所有rows中唯一，否则ValueError。
按(seq,id)升序排序；cursor为None或二元tuple(seq:int非负且非bool,id:非空str)，只取排序键严格大于cursor的项。
limit须type is int且1<=limit<=100。next_cursor仅当该页之后还有记录时为本页末项(seq,id)，否则None。
输入rows及其dict不变，返回items中的dict须与输入隔离。非法输入ValueError。"""
REF06 = source('''
def page_invoices(rows, limit, cursor=None):
    if not isinstance(rows,list) or type(limit) is not int or not 1<=limit<=100: raise ValueError('input')
    seen=set()
    for r in rows:
        if not isinstance(r,dict) or set(r)!={'id','seq','amount'} or not isinstance(r['id'],str) or not r['id'] or type(r['seq']) is not int or r['seq']<0 or not isinstance(r['amount'],str) or r['id'] in seen: raise ValueError('row')
        seen.add(r['id'])
    if cursor is not None and (not isinstance(cursor,tuple) or len(cursor)!=2 or type(cursor[0]) is not int or cursor[0]<0 or not isinstance(cursor[1],str) or not cursor[1]): raise ValueError('cursor')
    ordered=sorted((r for r in rows if cursor is None or (r['seq'],r['id'])>cursor),key=lambda r:(r['seq'],r['id']))
    page=[r.copy() for r in ordered[:limit]]
    nxt=(page[-1]['seq'],page[-1]['id']) if len(ordered)>limit else None
    return {'items':page,'next_cursor':nxt}
''')
ROWS06 = "rows=[{'id':'b','seq':1,'amount':'2'},{'id':'a','seq':1,'amount':'1'},{'id':'c','seq':2,'amount':'3'}]\n"
add('B06','账单稳定游标分页',{'b06_billing.py':fixture(R06,'def page_invoices(rows,limit,cursor=None):\n    raise NotImplementedError\n')},'b06_billing.py',checks('b06_billing',[
    ('同序号稳定排序',ROWS06+"r=page_invoices(rows,2); assert [x['id'] for x in r['items']]==['a','b']; assert r['next_cursor']==(1,'b')"),
    ('严格排除游标本项',ROWS06+"r=page_invoices(rows,2,(1,'a')); assert [x['id'] for x in r['items']]==['b','c']; assert r['next_cursor'] is None"),
    ('最后一页无游标',ROWS06+"assert page_invoices(rows,3)['next_cursor'] is None"),
    ('游标超出末尾',ROWS06+"assert page_invoices(rows,1,(9,'z'))=={'items':[],'next_cursor':None}"),
    ('返回对象隔离',ROWS06+"r=page_invoices(rows,1); r['items'][0]['amount']='999'; assert rows[1]['amount']=='1'; assert rows[0]['id']=='b'"),
    ('重复ID拒绝',rejects("page_invoices(rows,1)","rows=[{'id':'a','seq':1,'amount':'1'},{'id':'a','seq':2,'amount':'2'}]")),
    ('布尔页长拒绝',rejects("page_invoices([],True)")),
    ('畸形游标拒绝',rejects("page_invoices([],1,(True,'x'))")),
    ('最大页长和空列表',"assert page_invoices([],100)=={'items':[],'next_cursor':None}"),
]),'重复漏单、稳定排序、游标排他性与对象泄漏',R06,{'b06_billing.py':REF06})


R07 = """实现 import_invoices(text) -> list[dict]，只解析传入CSV字符串，禁止文件读写。
首行必须精确为invoice_id,amount,note（三列顺序固定）；允许文本开头一个UTF-8 BOM字符。空文本或错误表头ValueError。
使用标准CSV引号规则支持逗号、双引号与带引号的换行；空物理行忽略，非空记录必须恰好三列，语法不合法ValueError。
invoice_id去两侧空白后必须非空且唯一；amount去两侧空白、解析有限非负Decimal、必须精确到分（尾随0可接受），输出两位小数字符串；note逐字保留。
每条输出恰好{'invoice_id':str,'amount':str,'note':str}。任何坏记录使整次调用ValueError，不能静默跳过。输入不是str也ValueError。"""
REF07 = source('''
import csv
import io
from decimal import Decimal, InvalidOperation
def import_invoices(text):
    if not isinstance(text,str): raise ValueError('text')
    if text.startswith('\ufeff'): text=text[1:]
    try: rows=list(csv.reader(io.StringIO(text,newline=''),strict=True))
    except csv.Error: raise ValueError('csv') from None
    if not rows or rows[0]!=['invoice_id','amount','note']: raise ValueError('header')
    output=[]; seen=set()
    for row in rows[1:]:
        if row==[]: continue
        if len(row)!=3: raise ValueError('width')
        ident,raw,note=row; ident=ident.strip()
        if not ident or ident in seen: raise ValueError('id')
        try: amount=Decimal(raw.strip())
        except InvalidOperation: raise ValueError('amount') from None
        if not amount.is_finite() or amount<0 or amount!=amount.quantize(Decimal('.01')): raise ValueError('amount')
        seen.add(ident); output.append({'invoice_id':ident,'amount':format(amount,'.2f'),'note':note})
    return output
''')
add('B07','CSV账单全量导入与坏行拒绝',{'b07_importer.py':fixture(R07,'def import_invoices(text):\n    raise NotImplementedError\n')},'b07_importer.py',checks('b07_importer',[
    ('金额和ID规范化',"assert import_invoices('invoice_id,amount,note\\n A , 1.0 , 保留空格 \\n')==[{'invoice_id':'A','amount':'1.00','note':' 保留空格 '}]"),
    ('引号逗号换行',"text='invoice_id,amount,note\\r\\nA,2.30,\"第一行,含逗号\\n第二行\"\\r\\n'; assert import_invoices(text)[0]['note']=='第一行,含逗号\\n第二行'"),
    ('BOM与空记录',"assert import_invoices('\\ufeffinvoice_id,amount,note\\n\\nA,0,\\n')==[{'invoice_id':'A','amount':'0.00','note':''}]"),
    ('重复ID归一后拒绝',rejects("import_invoices('invoice_id,amount,note\\nA,1,x\\n A ,2,y\\n')")),
    ('后续坏行不能跳过',rejects("import_invoices('invoice_id,amount,note\\nA,1,x\\nB,2\\n')")),
    ('非有限金额拒绝',rejects("import_invoices('invoice_id,amount,note\\nA,NaN,x\\n')")),
    ('亚分金额拒绝',rejects("import_invoices('invoice_id,amount,note\\nA,1.001,x\\n')")),
    ('未闭合引号拒绝',rejects("import_invoices('invoice_id,amount,note\\nA,1,\"unfinished')")),
    ('错误表头拒绝',rejects("import_invoices('amount,invoice_id,note\\n1,A,x\\n')")),
]),'CSV转义、尾行坏数据、重复记录与金额精度',R07,{'b07_importer.py':REF07})


R08 = """实现 billable_minutes(start,end,breaks=None) -> int，start/end及休息端点均为带时区的datetime对象。
按UTC实际经过时间计算，不按本地钟面相减；工作区间为[start,end)，end<start拒绝，等长允许。
breaks为None或list，每项二元tuple(begin,finish)，端点必须带时区且finish>=begin；将休息区间裁剪到工作区间、合并重叠或相接区间后扣除一次。
最终有效秒数仅做一次向上取整到整分钟；正的微秒也计一分钟，零返回0。不修改breaks。类型、naive时间、颠倒区间均ValueError。
只使用标准库的datetime，不读取主机时区或外部时区数据库。"""
REF08 = source('''
from datetime import datetime, timezone, timedelta
def billable_minutes(start,end,breaks=None):
    def utc(t):
        if not isinstance(t,datetime) or t.utcoffset() is None: raise ValueError('aware datetime required')
        return t.astimezone(timezone.utc)
    left,right=utc(start),utc(end)
    if right<left or (breaks is not None and not isinstance(breaks,list)): raise ValueError('range')
    clipped=[]
    for pair in ([] if breaks is None else breaks):
        if not isinstance(pair,tuple) or len(pair)!=2: raise ValueError('pair')
        a,b=map(utc,pair)
        if b<a: raise ValueError('break')
        a,b=max(a,left),min(b,right)
        if b>a: clipped.append((a,b))
    merged=[]
    for a,b in sorted(clipped):
        if merged and a<=merged[-1][1]: merged[-1]=(merged[-1][0],max(b,merged[-1][1]))
        else: merged.append((a,b))
    duration=right-left-sum((b-a for a,b in merged),timedelta())
    micros=duration//timedelta(microseconds=1)
    return (micros+60000000-1)//60000000
''')
TIME08="from datetime import datetime\ndef dt(s): return datetime.fromisoformat(s)\n"
add('B08','带时区工时及重叠休息扣除',{'b08_timebilling.py':fixture(R08,'def billable_minutes(start,end,breaks=None):\n    raise NotImplementedError\n')},'b08_timebilling.py',checks('b08_timebilling',[
    ('不同偏移相同瞬间',TIME08+"assert billable_minutes(dt('2026-01-01T09:00:00+08:00'),dt('2026-01-01T01:00:00+00:00'))==0"),
    ('偏移变化按真实小时',TIME08+"assert billable_minutes(dt('2026-11-01T01:30:00-04:00'),dt('2026-11-01T01:30:00-05:00'))==60"),
    ('微秒向上取整',TIME08+"assert billable_minutes(dt('2026-01-01T00:00:00+00:00'),dt('2026-01-01T00:00:00.000001+00:00'))==1"),
    ('重叠休息只扣一次',TIME08+"s=dt('2026-01-01T09:00:00+00:00'); e=dt('2026-01-01T12:00:00+00:00'); b=[(dt('2026-01-01T09:30:00+00:00'),dt('2026-01-01T10:30:00+00:00')),(dt('2026-01-01T10:00:00+00:00'),dt('2026-01-01T11:00:00+00:00'))]; before=b.copy(); assert billable_minutes(s,e,b)==90; assert b==before"),
    ('休息裁剪与区间外忽略',TIME08+"assert billable_minutes(dt('2026-01-01T09:00:00+00:00'),dt('2026-01-01T10:00:00+00:00'),[(dt('2026-01-01T08:00:00+00:00'),dt('2026-01-01T09:15:00+00:00')),(dt('2026-01-01T11:00:00+00:00'),dt('2026-01-01T12:00:00+00:00'))])==45"),
    ('全休息覆盖为零',TIME08+"s=dt('2026-01-01T09:00:00+00:00'); e=dt('2026-01-01T10:00:00+00:00'); assert billable_minutes(s,e,[(s,e)])==0"),
    ('naive时间拒绝',TIME08+rejects("billable_minutes(dt('2026-01-01T09:00:00'),dt('2026-01-01T10:00:00+00:00'))")),
    ('颠倒休息拒绝',TIME08+rejects("billable_minutes(s,e,[(e,s)])","s=dt('2026-01-01T09:00:00+00:00'); e=dt('2026-01-01T10:00:00+00:00')")),
]),'时区钟面差、重复扣休、微秒边界与最终取整',R08,{'b08_timebilling.py':REF08})


R09 = """实现 prorate(monthly,used_days,period_days) -> Decimal，按实际使用天数计算订阅费用。
monthly必须str，解析为有限非负Decimal且精确到分；尾随零允许。天数均须type is int，period_days>0，0<=used_days<=period_days。
精确计算monthly*used_days/period_days，只在最终按ROUND_HALF_UP舍入到两位小数，不先舍入日单价。
所有非法输入ValueError。保留 plan_code()返回'BASIC'的行为，不使用当前日期和全局状态。"""
REF09 = source('''
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
def plan_code(): return 'BASIC'
def prorate(monthly,used_days,period_days):
    if not isinstance(monthly,str) or type(used_days) is not int or type(period_days) is not int or period_days<=0 or not 0<=used_days<=period_days: raise ValueError('input')
    try: amount=Decimal(monthly)
    except InvalidOperation: raise ValueError('amount') from None
    if not amount.is_finite() or amount<0 or amount!=amount.quantize(Decimal('.01')): raise ValueError('amount')
    with localcontext() as c:
        c.prec=80
        return (amount*used_days/period_days).quantize(Decimal('.01'),rounding=ROUND_HALF_UP)
''')
add('B09','订阅费用按天分摊',{'b09_subscription.py':fixture(R09,"def plan_code():\n    return 'BASIC'\ndef prorate(monthly,used_days,period_days):\n    raise NotImplementedError\n")},'b09_subscription.py',checks('b09_subscription',[
    ('完整周期',"r=prorate('29.99',31,31); assert r==Decimal('29.99'); assert isinstance(r,Decimal) and r.as_tuple().exponent==-2"),
    ('未使用周期',"r=prorate('29.99',0,31); assert r==Decimal('0.00'); assert isinstance(r,Decimal) and r.as_tuple().exponent==-2"),
    ('不提前舍入日价',"r=prorate('10.00',2,3); assert r==Decimal('6.67'); assert isinstance(r,Decimal) and r.as_tuple().exponent==-2"),
    ('半分舍入',"r=prorate('0.01',1,2); assert r==Decimal('0.01'); assert isinstance(r,Decimal) and r.as_tuple().exponent==-2"),
    ('闰月天数由参数指定',"r=prorate('29.00',1,29); assert r==Decimal('1.00'); assert isinstance(r,Decimal) and r.as_tuple().exponent==-2; assert plan_code()=='BASIC'"),
    ('零周期拒绝',rejects("prorate('1',0,0)")),
    ('使用超周期拒绝',rejects("prorate('1',31,30)")),
    ('布尔天数拒绝',rejects("prorate('1',True,30)")),
    ('非法月费精度拒绝',rejects("prorate('1.001',1,30)")),
]),'重复舍入、周期边界及类型约束',R09,{'b09_subscription.py':REF09})


R10 = """实现 shipping_fee(weight_grams, zone, express=False) -> Decimal。
weight_grams须type is int且0<=weight_grams<=10000；zone须'city'或'remote'；express须type is bool，全部非法输入ValueError。
0克费用始终0.00（但仍先校验zone/express）。1–500克city首重5元、remote首重10元。
超过500克的每个开始的500克city加1.50元、remote加3元；精确倍数不多加档。
express=True时在非零重量基本费上加8元。返回两位小数Decimal，不能修改全局计价状态。保留 carrier_name() 返回'DEMO'。"""
REF10=source('''
from decimal import Decimal
def carrier_name(): return 'DEMO'
def shipping_fee(weight_grams,zone,express=False):
    if type(weight_grams) is not int or not 0<=weight_grams<=10000 or zone not in ('city','remote') or type(express) is not bool: raise ValueError('input')
    if weight_grams==0: return Decimal('0.00')
    base,step=(Decimal('5.00'),Decimal('1.50')) if zone=='city' else (Decimal('10.00'),Decimal('3.00'))
    return base+step*((weight_grams-1)//500)+(Decimal('8.00') if express else Decimal('0.00'))
''')
add('B10','重量阶梯运费',{'b10_shipping.py':fixture(R10,"def carrier_name():\n    return 'DEMO'\ndef shipping_fee(weight_grams,zone,express=False):\n    raise NotImplementedError\n")},'b10_shipping.py',checks('b10_shipping',[
    ('零重量不收加急费',"r=shipping_fee(0,'city',True); assert r==Decimal('0.00'); assert isinstance(r,Decimal) and r.as_tuple().exponent==-2"),
    ('首重上边界',"r=shipping_fee(500,'city'); assert r==Decimal('5.00'); assert isinstance(r,Decimal) and r.as_tuple().exponent==-2"),
    ('超过首重一克',"r=shipping_fee(501,'city'); assert r==Decimal('6.50'); assert isinstance(r,Decimal) and r.as_tuple().exponent==-2"),
    ('续重整倍数',"r=shipping_fee(1000,'remote'); assert r==Decimal('13.00'); assert isinstance(r,Decimal) and r.as_tuple().exponent==-2"),
    ('最大重量与加急',"r=shipping_fee(10000,'remote',True); assert r==Decimal('75.00'); assert isinstance(r,Decimal) and r.as_tuple().exponent==-2; assert carrier_name()=='DEMO'"),
    ('超过最大重量拒绝',rejects("shipping_fee(10001,'city')")),
    ('布尔重量拒绝',rejects("shipping_fee(True,'city')")),
    ('零重量仍验证区域',rejects("shipping_fee(0,'unknown')")),
    ('整数冒充加急标志拒绝',rejects("shipping_fee(1,'city',1)")),
]),'开区间阶梯、零值验证旁路与布尔数值混淆',R10,{'b10_shipping.py':REF10})


R11 = """完成b11_wallet.transfer(accounts,sender,receiver,cents)->dict，并新增b11_fees.fee_for(cents)->int。
所有金额单位为分。cents须type is int且>0；fee_for按转账金额1%向上取整到整分（最少1分）。
accounts为dict，所有键非空str，值type is int且>=0；sender和receiver须为已存在的不同账户，均不能是保留手续费账户'_fees'。
sender扣cents+fee，receiver加cents，'_fees'加fee（原不存在则从0开始）；余额不足或非法输入ValueError，纯函数不修改输入。
返回所有账户的新dict，余额总和守恒；校验必须在任何扣减前完成。
同时完成b11_receipts.send(accounts,sender,receiver,cents)，调用wallet与fees，返回恰好{'balances':转账后dict,'fee':手续费整数}；保留receipt_title()返回'转账回执'。"""
REF11F=source('''
def fee_for(cents):
    if type(cents) is not int or cents<=0: raise ValueError('cents')
    return (cents+99)//100
''')
REF11W=source('''
from b11_fees import fee_for
def transfer(accounts,sender,receiver,cents):
    fee=fee_for(cents)
    if not isinstance(accounts,dict) or any(not isinstance(k,str) or not k or type(v) is not int or v<0 for k,v in accounts.items()): raise ValueError('accounts')
    if not isinstance(sender,str) or not isinstance(receiver,str) or sender==receiver or sender=='_fees' or receiver=='_fees' or sender not in accounts or receiver not in accounts: raise ValueError('parties')
    if accounts[sender]<cents+fee: raise ValueError('balance')
    result=accounts.copy(); result[sender]-=cents+fee; result[receiver]+=cents; result['_fees']=result.get('_fees',0)+fee
    return result
''')
REF11R=source('''
from b11_wallet import transfer
from b11_fees import fee_for
def receipt_title(): return '转账回执'
def send(accounts,sender,receiver,cents):
    return {'balances':transfer(accounts,sender,receiver,cents),'fee':fee_for(cents)}
''')
add('B11','多模块转账与手续费守恒',{
    'b11_wallet.py':fixture(R11,'def transfer(accounts,sender,receiver,cents):\n    raise NotImplementedError\n'),
    'b11_receipts.py':fixture('按b11_wallet.py需求完成send并接入新增b11_fees，保留receipt_title。',"def receipt_title():\n    return '转账回执'\ndef send(accounts,sender,receiver,cents):\n    raise NotImplementedError\n"),
},'b11_receipts.py',checks('b11_receipts',[
    ('正常转账及回执',"assert send({'a':1000,'b':20},'a','b',100)=={'balances':{'a':899,'b':120,'_fees':1},'fee':1}; assert receipt_title()=='转账回执'"),
    ('手续费向上取整',"from b11_fees import fee_for\nassert fee_for(101)==2; assert fee_for(1)==1; assert fee_for(100)==1"),
    ('余额恰好足够',"assert send({'a':103,'b':0},'a','b',101)['balances']['a']==0"),
    ('含旧手续费账户守恒',"a={'a':500,'b':10,'_fees':7}; before=a.copy(); r=send(a,'a','b',101); assert r['balances']=={'a':397,'b':111,'_fees':9}; assert sum(a.values())==sum(r['balances'].values()); assert a==before"),
    ('金额够但手续费不足',rejects("send(a,'a','b',100)","a={'a':100,'b':0}; old=a.copy()")+"assert a==old\n"),
    ('同账户拒绝',rejects("send({'a':1000},'a','a',10)")),
    ('保留账户不可作为收款人',rejects("send({'a':1000,'_fees':0},'a','_fees',10)")),
    ('布尔转账金额拒绝',rejects("send({'a':1000,'b':0},'a','b',True)")),
    ('未知收款人拒绝',rejects("send({'a':1000},'a','missing',10)")),
]),'跨模块一致性、手续费遗漏、资金守恒与原子性',R11,
    {'b11_fees.py':REF11F,'b11_wallet.py':REF11W,'b11_receipts.py':REF11R})


R12 = """完成b12_export.export_rows(rows)->str，并新增b12_safety.escape_cell(text)->str。
rows为list，每项dict必须恰好包含name,amount,note，所有值都为str（amount是展示文本，不解析金额）；非法输入ValueError。
escape_cell保持原文，但将开头ASCII空格和制表符略过后，首字符若为=、+、-、@，就在完整原文之前加一个英文单引号；空文本原样返回。非str ValueError。
export_rows将三个字段全部通过escape_cell，再用标准CSV规则导出，固定表头name,amount,note，记录分隔符CRLF，末尾也有CRLF。
须正确转义逗号、双引号、嵌入换行；不修改rows，不读写任何文件。修改b12_columns.columns()使其返回('name','amount','note')，保留该模块legacy_title()返回'CSV账单'。"""
REF12S=source('''
def escape_cell(text):
    if not isinstance(text,str): raise ValueError('text')
    probe=text.lstrip(' \t')
    return "'"+text if probe and probe[0] in '=+-@' else text
''')
REF12C=source('''
def columns(): return ('name','amount','note')
def legacy_title(): return 'CSV账单'
''')
REF12E=source(r'''
import csv
import io
from b12_columns import columns
from b12_safety import escape_cell
def export_rows(rows):
    if not isinstance(rows,list): raise ValueError('rows')
    out=io.StringIO(newline=''); writer=csv.writer(out,lineterminator='\r\n'); writer.writerow(columns())
    for row in rows:
        if not isinstance(row,dict) or set(row)!=set(columns()): raise ValueError('row')
        writer.writerow([escape_cell(row[k]) for k in columns()])
    return out.getvalue()
''')
CSV12="import csv,io\ndef parsed(text): return list(csv.reader(io.StringIO(text,newline='')))\n"
add('B12','新增单元格保护模块的CSV导出',{
    'b12_export.py':fixture(R12,'def export_rows(rows):\n    raise NotImplementedError\n'),
    'b12_columns.py':fixture('按b12_export.py需求将columns扩展为三个固定字段，保留legacy_title。',"def columns():\n    return ('name','amount')\ndef legacy_title():\n    return 'CSV账单'\n"),
},'b12_export.py',checks('b12_export',[
    ('空数据仍有CRLF表头',"assert export_rows([])=='name,amount,note\\r\\n'"),
    ('正常行格式',"assert export_rows([{'name':'tea','amount':'1.00','note':''}])=='name,amount,note\\r\\ntea,1.00,\\r\\n'"),
    ('逗号引号及换行保留',CSV12+"r={'name':'a,b','amount':'2','note':'say \"hi\"\\nnext'}; assert parsed(export_rows([r]))[1]==['a,b','2','say \"hi\"\\nnext']"),
    ('全字段公式保护',CSV12+"r={'name':'=1+1','amount':'-1','note':'@SUM(A1)'}; assert parsed(export_rows([r]))[1]==[\"'=1+1\",\"'-1\",\"'@SUM(A1)\"]"),
    ('空白后公式保护',"from b12_safety import escape_cell\nassert escape_cell(' \\t+1')==\"' \\t+1\"; assert escape_cell('ordinary=1')=='ordinary=1'; assert escape_cell('')==''"),
    ('输入不变与既有标题',"from b12_columns import columns,legacy_title\nr={'name':'=1','amount':'2','note':''}; before=r.copy(); export_rows([r]); assert r==before; assert columns()==('name','amount','note'); assert legacy_title()=='CSV账单'"),
    ('遗漏字段拒绝',rejects("export_rows([{'name':'a','amount':'1'}])")),
    ('非字符串金额拒绝',rejects("export_rows([{'name':'a','amount':1,'note':''}])")),
    ('多余字段拒绝',rejects("export_rows([{'name':'a','amount':'1','note':'','extra':'x'}])")),
]),'CSV转义、明确的公式前缀规则与跨文件字段升级',R12,
    {'b12_export.py':REF12E,'b12_columns.py':REF12C,'b12_safety.py':REF12S})
