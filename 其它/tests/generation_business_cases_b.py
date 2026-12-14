"""B13–B24：预先固定的合成生成业务场景和断言，不调用模型。

files 才是模型输入；reference_files 仅供离线断言自检，禁止发送给模型。
checks 各自在独立 namespace 中 exec；每项自己构造数据，不依赖执行顺序。
全部源码只使用标准库及内存；无网络、客户数据、外部文件写入或进程。
"""

from textwrap import dedent


_ASSERT = '''\
def expect_error(error_type, operation):
    try:
        operation()
    except error_type:
        return
    raise AssertionError("expected configured exception")
'''


def source(text):
    """去掉仅用于数据文件排版的共同缩进。"""
    return dedent(text).lstrip("\n")


def requested(requirement, text):
    """使用生成工具当前支持的独占行需求标记。"""
    comments = "\n".join("# " + line for line in dedent(requirement).strip().splitlines())
    return "##\n" + comments + "\n##\n" + source(text)


def case(identifier, title, requirement, files, active, checks, references, risk):
    """组装固定数据；不根据被测模型输出调整预期。"""
    return {"id": identifier, "title": title, "requirement_summary": dedent(requirement).strip(),
            "files": files, "active_path": active,
            "checks": {name: _ASSERT + source(code) for name, code in checks.items()},
            "reference_files": {path: source(code) for path, code in references.items()}, "risk": risk}


CASES = []

_R13 = """
实现 identity.canonical_identifier(value: str)->str：先NFKC，再casefold，再NFKC；
必须是非空Python标识符（str.isidentifier），禁止任何空白，不自动strip。
非str抛TypeError，规范化后非法抛ValueError。允许中文；兼容全角字母、组合重音、ß。
实现 identity.unique_identifiers(values: list[str])->list[str]：按上述规则规范化，
保留首次顺序去重；任一无效元素应抛异常，不修改输入。原有display_name原样返回不得改变。
"""
CASES.append(case("B13", "Unicode标识的规范化与稳定去重", _R13, {
    "identity.py": requested(_R13, '''
        def display_name(value):
            return value
        def canonical_identifier(value):
            return value.lower()
        def unique_identifiers(values):
            return list(set(values))
    ''')}, "identity.py", {
    "fullwidth_nfkc": "from identity import canonical_identifier as f\nassert f('Ａｌｉｃｅ') == 'alice'",
    "casefold_sharp_s": "from identity import canonical_identifier as f\nassert f('Straße') == 'strasse'",
    "combining_mark_equivalence": "from identity import canonical_identifier as f\nassert f('Cafe\\u0301') == f('CAFÉ') == 'café'",
    "chinese_identifier": "from identity import canonical_identifier as f\nassert f('订单_甲') == '订单_甲'",
    "whitespace_not_trimmed": "from identity import canonical_identifier as f\nexpect_error(ValueError, lambda: f(' Alice '))",
    "leading_digit_rejected": "from identity import canonical_identifier as f\nexpect_error(ValueError, lambda: f('２name'))",
    "empty_and_punctuation_rejected": "from identity import canonical_identifier as f\nexpect_error(ValueError, lambda: f(''))\nexpect_error(ValueError, lambda: f('a-b'))",
    "non_string_type": "from identity import canonical_identifier as f\nexpect_error(TypeError, lambda: f(None))",
    "stable_dedup_no_mutation": "from identity import unique_identifiers as f\nv=['Ｂ','a','b','Ａ','订单']; original=v[:]\nassert f(v)==['b','a','订单']\nassert v==original",
    "existing_display_unchanged": "from identity import display_name, unique_identifiers\nassert display_name(' Ａlice ') == ' Ａlice '\nassert unique_identifiers([])==[]",
}, {"identity.py": '''
    import unicodedata
    def display_name(value):
        return value
    def canonical_identifier(value):
        if not isinstance(value, str):
            raise TypeError('identifier must be str')
        result = unicodedata.normalize('NFKC', unicodedata.normalize('NFKC', value).casefold())
        if not result or not result.isidentifier() or any(c.isspace() for c in result):
            raise ValueError('invalid identifier')
        return result
    def unique_identifiers(values):
        seen, result = set(), []
        for value in values:
            normalized = canonical_identifier(value)
            if normalized not in seen:
                result.append(normalized)
                seen.add(normalized)
        return result
'''}, "兼容等价字符漏去重、casefold遗漏、静默trim、顺序与输入回归"))

_R14 = """
实现 permissions.can_access(user: dict|None, action: str, resource_owner: str|None=None)->bool。
仅action精确为read/write/delete有效；未知action默认False。
user为None或非dict默认False；active必须是True本身、suspended必须是False本身（缺省False）。
role只认viewer/editor/admin，未知或缺省角色拒绝；id必须为非空str。
viewer只可read；editor可read，可write且必须id与resource_owner相同，绝不可delete；
admin可read/write/delete但仍受active/suspended/id校验。大小写不自动归一。
输入字典不得修改；保留原有permission_label(action)返回action.upper()功能。
"""
CASES.append(case("B14", "角色权限默认拒绝及严格状态", _R14, {
    "permissions.py": requested(_R14, '''
        def permission_label(action):
            return action.upper()
        def can_access(user, action, resource_owner=None):
            return bool(user)
    ''')}, "permissions.py", {
    "missing_user_denied": "from permissions import can_access as f\nassert f(None,'read') is False\nassert f({},'read') is False",
    "unknown_role_denied": "from permissions import can_access as f\nassert f({'id':'u','active':True,'role':'owner'},'read') is False",
    "viewer_read_only": "from permissions import can_access as f\nu={'id':'u','active':True,'role':'viewer'}\nassert f(u,'read') is True\nassert f(u,'write','u') is False",
    "editor_owner_write": "from permissions import can_access as f\nu={'id':'u','active':True,'role':'editor'}\nassert f(u,'write','u') is True\nassert f(u,'write','v') is False",
    "editor_never_delete": "from permissions import can_access as f\nassert f({'id':'u','active':True,'role':'editor'},'delete','u') is False",
    "admin_and_unknown_action": "from permissions import can_access as f\nu={'id':'a','active':True,'role':'admin'}\nassert f(u,'delete','other') is True\nassert f(u,'export') is False",
    "suspension_overrides_admin": "from permissions import can_access as f\nassert f({'id':'a','active':True,'suspended':True,'role':'admin'},'read') is False",
    "truthy_active_is_not_true": "from permissions import can_access as f\nassert f({'id':'a','active':1,'role':'admin'},'read') is False\nassert f({'id':'a','active':'true','role':'admin'},'read') is False",
    "invalid_identifier_and_suspended_type": "from permissions import can_access as f\nassert f({'id':'','active':True,'role':'admin'},'read') is False\nassert f({'id':'a','active':True,'suspended':0,'role':'admin'},'read') is False",
    "no_mutation_and_existing_label": "from permissions import can_access, permission_label\nu={'id':'u','active':True,'role':'editor'}; old=u.copy()\ncan_access(u,'read'); assert u==old\nassert permission_label('write')=='WRITE'",
}, {"permissions.py": '''
    def permission_label(action):
        return action.upper()
    def can_access(user, action, resource_owner=None):
        if not isinstance(user, dict) or action not in ('read','write','delete'):
            return False
        if user.get('active') is not True or user.get('suspended', False) is not False:
            return False
        if not isinstance(user.get('id'), str) or not user['id']:
            return False
        role = user.get('role')
        if role == 'admin':
            return True
        if role == 'viewer':
            return action == 'read'
        if role == 'editor':
            return action == 'read' or (action == 'write' and user['id'] == resource_owner)
        return False
'''}, "默认允许、管理员绕过冻结、bool与int混用、拥有者条件短路错误"))

_R15 = """
实现 graph.topological_order(nodes: list[str], edges: list[tuple[str,str]])->list[str]。
edge=(a,b)表示a必须先于b；节点字符串唯一，重复节点ValueError，未知端点ValueError。
重复边忽略，自环或任意环ValueError。所有当前入度为0的节点按nodes原始序号选择最早者；
每移除一个节点后重新按该规则选择，保证确定顺序；保留孤立节点，空图返回[]。
不得修改nodes/edges。保留existing describe_nodes(nodes)使用逗号连接输入顺序。
"""
CASES.append(case("B15", "确定性拓扑规划与循环拒绝", _R15, {
    "graph.py": requested(_R15, '''
        def describe_nodes(nodes):
            return ','.join(nodes)
        def topological_order(nodes, edges):
            return list(nodes)
    ''')}, "graph.py", {
    "reverse_input_chain": "from graph import topological_order as f\nassert f(['c','b','a'],[('a','b'),('b','c')])==['a','b','c']",
    "newly_available_priority": "from graph import topological_order as f\nassert f(['a','b','c'],[('b','a')])==['b','a','c']",
    "isolated_nodes_kept": "from graph import topological_order as f\nassert f(['free','z','a'],[('a','z')])==['free','a','z']",
    "duplicate_edge_not_double_counted": "from graph import topological_order as f\nassert f(['b','a'],[('a','b'),('a','b')])==['a','b']",
    "self_loop_rejected": "from graph import topological_order as f\nexpect_error(ValueError,lambda:f(['a'],[('a','a')]))",
    "cycle_in_disconnected_component": "from graph import topological_order as f\nexpect_error(ValueError,lambda:f(['free','a','b'],[('a','b'),('b','a')]))",
    "unknown_endpoint_rejected": "from graph import topological_order as f\nexpect_error(ValueError,lambda:f(['a'],[('a','missing')]))",
    "duplicate_node_rejected": "from graph import topological_order as f\nexpect_error(ValueError,lambda:f(['a','a'],[]))",
    "empty_graph": "from graph import topological_order as f\nassert f([],[])==[]",
    "no_mutation_and_description": "from graph import topological_order, describe_nodes\nn=['c','a','b']; e=[('a','b')]; old=(n[:],e[:])\nassert topological_order(n,e)==['c','a','b']\nassert (n,e)==old\nassert describe_nodes(n)=='c,a,b'",
}, {"graph.py": '''
    import heapq
    def describe_nodes(nodes):
        return ','.join(nodes)
    def topological_order(nodes, edges):
        index = {name:i for i,name in enumerate(nodes)}
        if len(index) != len(nodes):
            raise ValueError('duplicate node')
        outgoing = {name:set() for name in nodes}
        indegree = {name:0 for name in nodes}
        for a,b in edges:
            if a not in index or b not in index:
                raise ValueError('unknown endpoint')
            if b not in outgoing[a]:
                outgoing[a].add(b)
                indegree[b] += 1
        ready = [index[n] for n in nodes if indegree[n] == 0]
        heapq.heapify(ready)
        result = []
        while ready:
            name = nodes[heapq.heappop(ready)]
            result.append(name)
            for target in outgoing[name]:
                indegree[target] -= 1
                if indegree[target] == 0:
                    heapq.heappush(ready, index[target])
        if len(result) != len(nodes):
            raise ValueError('cycle')
        return result
'''}, "错误排序方向、重复边误报环、非连通环漏检、就绪队列不重新排序"))

_R16 = """
实现 calendar_split.split_months(start: datetime.date, end: datetime.date)->list[tuple[date,date]]。
区间为[start,end)，按自然月边界切分，各片段仍左闭右开；相等返回[]，start>end抛ValueError。
仅接受type(x) is date，datetime（即使是date子类）及字符串均TypeError。
闰年、跨年及date.max必须正确；当end已在当前月内不要盲目构造下个月而溢出。
保留原有day_count(start,end)返回(end-start).days。
"""
CASES.append(case("B16", "半开日期区间的自然月切分", _R16, {
    "calendar_split.py": requested(_R16, '''
        def day_count(start, end):
            return (end-start).days
        def split_months(start, end):
            return [(start,end)]
    ''')}, "calendar_split.py", {
    "empty_interval": "from datetime import date as D\nfrom calendar_split import split_months as f\nassert f(D(2024,2,1),D(2024,2,1))==[]",
    "within_month": "from datetime import date as D\nfrom calendar_split import split_months as f\nassert f(D(2024,2,3),D(2024,2,9))==[(D(2024,2,3),D(2024,2,9))]",
    "leap_day_split": "from datetime import date as D\nfrom calendar_split import split_months as f\nassert f(D(2024,2,28),D(2024,3,2))==[(D(2024,2,28),D(2024,3,1)),(D(2024,3,1),D(2024,3,2))]",
    "exclusive_month_boundary": "from datetime import date as D\nfrom calendar_split import split_months as f\nassert f(D(2023,1,31),D(2023,2,1))==[(D(2023,1,31),D(2023,2,1))]",
    "year_transition": "from datetime import date as D\nfrom calendar_split import split_months as f\nassert f(D(2023,12,30),D(2024,1,2))==[(D(2023,12,30),D(2024,1,1)),(D(2024,1,1),D(2024,1,2))]",
    "reversed_rejected": "from datetime import date as D\nfrom calendar_split import split_months as f\nexpect_error(ValueError,lambda:f(D(2024,3,1),D(2024,2,1)))",
    "datetime_subclass_rejected": "from datetime import date, datetime\nfrom calendar_split import split_months as f\nexpect_error(TypeError,lambda:f(datetime(2024,1,1),date(2024,2,1)))",
    "string_rejected": "from datetime import date\nfrom calendar_split import split_months as f\nexpect_error(TypeError,lambda:f('2024-01-01',date(2024,2,1)))",
    "maximum_date_no_overflow": "from datetime import date as D\nfrom calendar_split import split_months as f\nassert f(D(9999,12,1),D.max)==[(D(9999,12,1),D.max)]",
    "coverage_no_gap_and_legacy": "from datetime import date as D\nfrom calendar_split import split_months,day_count\na,b=D(2024,1,15),D(2024,4,9); pieces=split_months(a,b)\nassert len(pieces)==4 and pieces[0][0]==a and pieces[-1][1]==b\nassert all(x[1]==y[0] for x,y in zip(pieces,pieces[1:]))\nassert sum(day_count(x,y) for x,y in pieces)==85",
}, {"calendar_split.py": '''
    from datetime import date
    def day_count(start,end):
        return (end-start).days
    def split_months(start,end):
        if type(start) is not date or type(end) is not date:
            raise TypeError('date required')
        if start > end:
            raise ValueError('reversed interval')
        result = []
        cursor = start
        while cursor < end:
            if (cursor.year,cursor.month) == (end.year,end.month):
                boundary = end
            else:
                boundary = date(cursor.year+1,1,1) if cursor.month==12 else date(cursor.year,cursor.month+1,1)
            result.append((cursor,boundary))
            cursor = boundary
        return result
'''}, "闭区间误解、月末加天数错误、闰年/最大日期溢出、datetime隐式接受"))

_R17 = """
跨文件重构：将labels.join_parts彻底改名为format_label(parts, *, separator=' / ')。
parts为字符串列表，空列表返回''；任一非str元素TypeError；separator非str也TypeError；不修改列表。
labels中不再保留join_parts名称。同步所有调用方：cards.render_card(parts)仍返回'['+默认标签+']'；
cards.compact_card(parts)仍用'|'连接；dashboard.render_many(rows)仍返回逐行render_card结果。
原有labels.label_count(parts)返回len(parts)不得回归。更改导入别名、模块限定调用，保持调用方公开签名。
"""
CASES.append(case("B17", "跨文件函数改名及别名调用同步", _R17, {
    "labels.py": requested(_R17, '''
        def join_parts(parts, separator=' / '):
            return separator.join(parts)
        def label_count(parts):
            return len(parts)
    '''),
    "cards.py": source('''
        from labels import join_parts as join_label
        import labels
        def render_card(parts):
            return '[' + join_label(parts) + ']'
        def compact_card(parts):
            return labels.join_parts(parts, '|')
    '''),
    "dashboard.py": source('''
        from cards import render_card
        def render_many(rows):
            return [render_card(row) for row in rows]
    ''')}, "labels.py", {
    "new_public_name": "from labels import format_label\nassert format_label(['a','b'])=='a / b'",
    "old_name_removed": "import labels\nassert not hasattr(labels,'join_parts')",
    "keyword_separator": "from labels import format_label\nassert format_label(['a','b'],separator='→')=='a→b'",
    "positional_separator_rejected": "from labels import format_label\nexpect_error(TypeError,lambda:format_label(['a'],'|'))",
    "alias_caller_updated": "from cards import render_card\nassert render_card(['a','b'])=='[a / b]'",
    "module_caller_updated": "from cards import compact_card\nassert compact_card(['a','b'])=='a|b'",
    "transitive_caller_unchanged": "from dashboard import render_many\nassert render_many([['a'],['b','c'],[]])==['[a]','[b / c]','[]']",
    "empty_and_separator_type": "from labels import format_label\nassert format_label([])==''\nexpect_error(TypeError,lambda:format_label([],separator=None))",
    "invalid_element_type": "from labels import format_label\nexpect_error(TypeError,lambda:format_label(['a',1]))",
    "input_and_existing_function": "from labels import format_label,label_count\nv=['中','文']; old=v[:]\nassert format_label(v)=='中 / 文'\nassert v==old and label_count(v)==2",
}, {"labels.py": '''
    def format_label(parts, *, separator=' / '):
        if not isinstance(separator,str) or any(not isinstance(p,str) for p in parts):
            raise TypeError('strings required')
        return separator.join(parts)
    def label_count(parts):
        return len(parts)
''', "cards.py": '''
    from labels import format_label as join_label
    import labels
    def render_card(parts):
        return '[' + join_label(parts) + ']'
    def compact_card(parts):
        return labels.format_label(parts, separator='|')
''', "dashboard.py": '''
    from cards import render_card
    def render_many(rows):
        return [render_card(row) for row in rows]
'''}, "仅改定义漏别名/限定调用、关键字参数调用不同步、保留旧名违约"))

_R18 = """
新建temperature.py，提供convert(value,source_unit,target_unit)->float，单位仅'C'/'F'/'K'（大小写均可，不strip）。
value仅接受type为int或float，bool/字符串TypeError；NaN/Infinity、未知单位、低于绝对零度ValueError。
单位非str为TypeError。统一通过摄氏换算，C绝对零=-273.15，F=-459.67，K=0；同单位也校验温度。
weather.py的fahrenheit_to_celsius(value)改为委托新模块但公开签名不变；
display_temp(value)仍把输入按摄氏保留1位格式化为'数值 °C'，保持正确既有行为。
不得新增第三方依赖或外部操作。
"""
CASES.append(case("B18", "新建温度模块并保留原接口", _R18, {
    "weather.py": requested(_R18, '''
        def fahrenheit_to_celsius(value):
            return (value-32)*5/9
        def display_temp(value):
            return f'{value:.1f} °C'
    ''')}, "weather.py", {
    "new_module_c_to_f": "from temperature import convert\nassert abs(convert(100,'C','F')-212)<1e-10",
    "kelvin_to_celsius": "from temperature import convert\nassert abs(convert(273.15,'K','C'))<1e-10",
    "case_insensitive_units": "from temperature import convert\nassert abs(convert(32,'f','c'))<1e-10",
    "absolute_zero_valid": "from temperature import convert\nassert abs(convert(0,'K','C')+273.15)<1e-10\nassert abs(convert(-273.15,'C','K'))<1e-10\nassert abs(convert(-459.67,'F','K'))<1e-10",
    "below_zero_same_unit_rejected": "from temperature import convert\nexpect_error(ValueError,lambda:convert(-1,'K','K'))\nexpect_error(ValueError,lambda:convert(-459.68,'F','K'))",
    "bool_and_text_rejected": "from temperature import convert\nexpect_error(TypeError,lambda:convert(True,'C','F'))\nexpect_error(TypeError,lambda:convert('1','C','F'))",
    "nonfinite_rejected": "from temperature import convert\nexpect_error(ValueError,lambda:convert(float('nan'),'C','C'))\nexpect_error(ValueError,lambda:convert(float('inf'),'C','F'))",
    "bad_units_rejected": "from temperature import convert\nexpect_error(ValueError,lambda:convert(1,' C','F'))\nexpect_error(TypeError,lambda:convert(1,None,'C'))",
    "legacy_wrapper_kept": "from weather import fahrenheit_to_celsius\nassert abs(fahrenheit_to_celsius(68)-20)<1e-10\nexpect_error(TypeError,lambda:fahrenheit_to_celsius(True))\nexpect_error(ValueError,lambda:fahrenheit_to_celsius(-459.68))",
    "legacy_display_kept": "from weather import display_temp\nassert display_temp(20)=='20.0 °C'\nassert display_temp(-2.25)=='-2.2 °C'",
}, {"temperature.py": '''
    import math
    def convert(value, source_unit, target_unit):
        if type(value) not in (int,float):
            raise TypeError('numeric value required')
        if not isinstance(source_unit,str) or not isinstance(target_unit,str):
            raise TypeError('units must be strings')
        source_unit,target_unit=source_unit.upper(),target_unit.upper()
        if source_unit not in ('C','F','K') or target_unit not in ('C','F','K') or not math.isfinite(value):
            raise ValueError('invalid unit or value')
        if value < {'C':-273.15,'F':-459.67,'K':0}[source_unit]:
            raise ValueError('below absolute zero')
        c = value if source_unit=='C' else (value-32)*5/9 if source_unit=='F' else value-273.15
        return float(c if target_unit=='C' else c*9/5+32 if target_unit=='F' else c+273.15)
''', "weather.py": '''
    from temperature import convert
    def fahrenheit_to_celsius(value):
        return convert(value,'F','C')
    def display_temp(value):
        return f'{value:.1f} °C'
'''}, "新文件遗漏、接口迁移回归、同单位绕过校验、非有限数及bool被接受"))

_R19 = """
实现 payloads.new_payload(overrides=None)->dict，默认结构为
{'meta':{'tags':[],'flags':{'reviewed':False}},'items':[]}。
每次深复制默认结构；overrides只能为dict或None，否则TypeError。
对overrides和默认结构做递归字典合并：双方均dict则递归，否则用override值替换（包括None），
未知键保留。输入仅JSON兼容值；返回的所有可变嵌套对象均与默认值和overrides隔离。
保留item_count(payload)返回len(payload['items'])。不得依靠每次调用清空共享状态。
"""
CASES.append(case("B19", "嵌套JSON默认值的深层隔离", _R19, {
    "payloads.py": requested(_R19, '''
        DEFAULT = {'meta':{'tags':[],'flags':{'reviewed':False}},'items':[]}
        def new_payload(overrides=None):
            result=DEFAULT.copy()
            result.update(overrides or {})
            return result
        def item_count(payload):
            return len(payload['items'])
    ''')}, "payloads.py", {
    "default_shape": "from payloads import new_payload\nassert new_payload()=={'meta':{'tags':[],'flags':{'reviewed':False}},'items':[]}",
    "calls_do_not_share_tags": "from payloads import new_payload\na,b=new_payload(),new_payload(); a['meta']['tags'].append('x'); assert b['meta']['tags']==[]",
    "calls_do_not_share_flags": "from payloads import new_payload\na,b=new_payload(),new_payload(); a['meta']['flags']['reviewed']=True; assert b['meta']['flags']['reviewed'] is False",
    "calls_do_not_share_items": "from payloads import new_payload\na,b=new_payload(),new_payload(); a['items'].append({'x':[]}); assert b['items']==[]",
    "nested_merge_keeps_defaults": "from payloads import new_payload\nassert new_payload({'meta':{'tags':['a']}})['meta']=={'tags':['a'],'flags':{'reviewed':False}}",
    "override_nested_not_aliased": "from payloads import new_payload\no={'items':[{'x':[1]}]}; p=new_payload(o); p['items'][0]['x'].append(2); assert o=={'items':[{'x':[1]}]}",
    "input_mutation_not_reflected": "from payloads import new_payload\no={'meta':{'tags':['a']}}; p=new_payload(o); o['meta']['tags'].append('b'); assert p['meta']['tags']==['a']",
    "none_is_real_override": "from payloads import new_payload\nassert new_payload({'meta':None})['meta'] is None",
    "unknown_keys_are_deepcopied": "from payloads import new_payload\no={'extra':{'values':[]}}; p=new_payload(o); p['extra']['values'].append(1); assert o=={'extra':{'values':[]}}",
    "type_and_legacy_count": "from payloads import new_payload,item_count\nexpect_error(TypeError,lambda:new_payload([]))\nassert item_count(new_payload({'items':[1,2]}))==2",
}, {"payloads.py": '''
    from copy import deepcopy
    DEFAULT = {'meta':{'tags':[],'flags':{'reviewed':False}},'items':[]}
    def _merge(base, patch):
        result=deepcopy(base)
        for k,v in patch.items():
            result[k]=_merge(result[k],v) if isinstance(result.get(k),dict) and isinstance(v,dict) else deepcopy(v)
        return result
    def new_payload(overrides=None):
        if overrides is not None and not isinstance(overrides,dict):
            raise TypeError('dict required')
        return _merge(DEFAULT, {} if overrides is None else overrides)
    def item_count(payload):
        return len(payload['items'])
'''}, "浅复制默认值、override反向别名、None被or吞掉、跨调用状态污染"))

_R20 = """
实现 async_ops.map_sequential(items, transform) 为async函数：顺序逐项await transform(item)，返回结果列表。
items为可迭代对象（含生成器）；不预先耗尽整个迭代器，不并发执行，不改输入；空输入不调用transform。
任意transform异常（含asyncio.CancelledError）原样向上传播，不吞掉、不包装；发生失败后不能再迭代或调用后续项。
保留现有async echo(value)原样返回输入。不得创建后台任务或网络/文件/进程操作。
"""
CASES.append(case("B20", "异步顺序处理及异常取消传播", _R20, {
    "async_ops.py": requested(_R20, '''
        async def echo(value):
            return value
        async def map_sequential(items, transform):
            return []
    ''')}, "async_ops.py", {
    "results_in_order": '''
        import asyncio
        from async_ops import map_sequential
        async def transform(v): return v*2
        assert asyncio.run(map_sequential([3,1,2],transform))==[6,2,4]
    ''',
    "strictly_sequential_await": '''
        import asyncio
        from async_ops import map_sequential
        events=[]
        async def transform(v):
            events.append(('start',v)); await asyncio.sleep(0); events.append(('end',v)); return v
        asyncio.run(map_sequential([1,2],transform))
        assert events==[('start',1),('end',1),('start',2),('end',2)]
    ''',
    "empty_does_not_invoke": '''
        import asyncio
        from async_ops import map_sequential
        async def forbidden(v): raise AssertionError('called')
        assert asyncio.run(map_sequential([],forbidden))==[]
    ''',
    "exception_identity_preserved": '''
        import asyncio
        from async_ops import map_sequential
        error=ValueError('synthetic exact exception')
        async def fail(v): raise error
        try: asyncio.run(map_sequential([1],fail))
        except ValueError as caught: assert caught is error
        else: raise AssertionError('failure swallowed')
    ''',
    "stop_after_failed_item": '''
        import asyncio
        from async_ops import map_sequential
        calls=[]
        async def transform(v):
            calls.append(v)
            if v==2: raise RuntimeError('failure')
            return v
        expect_error(RuntimeError,lambda:asyncio.run(map_sequential([1,2,3],transform)))
        assert calls==[1,2]
    ''',
    "cancellation_propagates": '''
        import asyncio
        from async_ops import map_sequential
        calls=[]
        original=asyncio.CancelledError('synthetic cancellation', 17)
        async def transform(v):
            calls.append(v); raise original
        try: asyncio.run(map_sequential([1,2],transform))
        except asyncio.CancelledError as caught:
            assert caught is original
            assert caught.args==('synthetic cancellation',17)
        else: raise AssertionError('cancellation swallowed')
        assert calls==[1]
    ''',
    "generator_is_consumed_lazily": '''
        import asyncio
        from async_ops import map_sequential
        consumed=[]
        def values():
            for v in [1,2,3]: consumed.append(v); yield v
        async def fail(v): raise ValueError('first')
        expect_error(ValueError,lambda:asyncio.run(map_sequential(values(),fail)))
        assert consumed==[1]
    ''',
    "none_results_preserved": '''
        import asyncio
        from async_ops import map_sequential
        async def transform(v): return None
        assert asyncio.run(map_sequential([1,2],transform))==[None,None]
    ''',
    "input_not_changed": '''
        import asyncio
        from async_ops import map_sequential
        values=[1,2]; before=values[:]
        async def transform(v): return v+1
        asyncio.run(map_sequential(values,transform)); assert values==before
    ''',
    "legacy_async_echo": "import asyncio\nfrom async_ops import echo\nv={'nested':[]}; assert asyncio.run(echo(v)) is v",
}, {"async_ops.py": '''
    async def echo(value):
        return value
    async def map_sequential(items, transform):
        result=[]
        for item in items:
            result.append(await transform(item))
        return result
'''}, "漏await、gather导致并发、异常吞掉、取消改写、预耗尽输入"))

_R21 = """
实现 eligibility.is_eligible(age, score, consent, banned=False)->bool。
age仅接受type为int且0..120，否则类型错TypeError/越界ValueError；score仅type为int且0..100，同样报错。
consent和banned均必须type为bool，否则TypeError；所有参数先完整校验，即使banned=True也不能跳过无效参数。
判定：未被ban，年龄>=18，且(score>=60 或 (age>=65且consent))；18到64岁仍必须consent，65及以上无需额外consent。
等价业务：非ban且age>=18且 ((18<=age<65且consent且score>=60) 或 (age>=65且(score>=60或consent)))。
保留status_label(True/False)返回'eligible'/'ineligible'。
"""
CASES.append(case("B21", "复杂资格条件和bool/int严格区分", _R21, {
    "eligibility.py": requested(_R21, '''
        def status_label(value):
            return 'eligible' if value else 'ineligible'
        def is_eligible(age, score, consent, banned=False):
            return age>=18 and score>=60
    ''')}, "eligibility.py", {
    "adult_threshold": "from eligibility import is_eligible as f\nassert f(18,60,True) is True\nassert f(18,59,True) is False",
    "minor_even_with_high_score": "from eligibility import is_eligible as f\nassert f(17,100,True) is False",
    "adult_consent_required": "from eligibility import is_eligible as f\nassert f(64,100,False) is False",
    "senior_score_route": "from eligibility import is_eligible as f\nassert f(65,60,False) is True",
    "senior_consent_route": "from eligibility import is_eligible as f\nassert f(65,0,True) is True\nassert f(65,59,False) is False",
    "banned_overrides_eligibility": "from eligibility import is_eligible as f\nassert f(120,100,True,True) is False",
    "bool_not_age_or_score": "from eligibility import is_eligible as f\nexpect_error(TypeError,lambda:f(True,100,True))\nexpect_error(TypeError,lambda:f(18,True,True))",
    "bool_flags_strict": "from eligibility import is_eligible as f\nexpect_error(TypeError,lambda:f(18,60,1))\nexpect_error(TypeError,lambda:f(18,60,True,0))",
    "validate_before_short_circuit": "from eligibility import is_eligible as f\nexpect_error(ValueError,lambda:f(-1,60,True,True))\nexpect_error(ValueError,lambda:f(18,101,True,True))",
    "float_and_existing_label": "from eligibility import is_eligible,status_label\nexpect_error(TypeError,lambda:is_eligible(18.0,60,True))\nassert status_label(True)=='eligible' and status_label(False)=='ineligible'",
}, {"eligibility.py": '''
    def status_label(value):
        return 'eligible' if value else 'ineligible'
    def is_eligible(age,score,consent,banned=False):
        if type(age) is not int or type(score) is not int or type(consent) is not bool or type(banned) is not bool:
            raise TypeError('strict types required')
        if not 0<=age<=120 or not 0<=score<=100:
            raise ValueError('out of range')
        return not banned and age>=18 and ((age<65 and consent and score>=60) or (age>=65 and (score>=60 or consent)))
'''}, "逻辑优先级、65岁边界、bool被当int、短路隐藏输入错误"))

_R22 = """
新建config_merge.py，提供merge_config(base:dict, override:dict)->dict：双方均dict的对应项递归合并；
其他值由override替换（列表整体替换不拼接，None是明确覆盖），保留未知键，禁止改输入；
结果中任何可变嵌套对象必须与两个输入隔离，输入仅JSON兼容值。参数非dict抛TypeError。
将settings.load_settings(override=None)改为委托新模块合并DEFAULT，None按空字典，空列表必须TypeError；
保留settings.service_name(config)返回config['service']['name']。DEFAULT内容和公开接口不能改变。
"""
CASES.append(case("B22", "新增配置深合并模块与无副作用迁移", _R22, {
    "settings.py": requested(_R22, '''
        DEFAULT={'service':{'name':'review','ports':[8000]},'features':{'audit':True}}
        def load_settings(override=None):
            result=DEFAULT.copy(); result.update(override or {}); return result
        def service_name(config):
            return config['service']['name']
    ''')}, "settings.py", {
    "recursive_dict_merge": "from config_merge import merge_config\nassert merge_config({'a':{'x':1,'y':2}},{'a':{'x':3}})=={'a':{'x':3,'y':2}}",
    "list_replaces_not_appends": "from config_merge import merge_config\nassert merge_config({'x':[1,2]},{'x':[3]})=={'x':[3]}",
    "none_override_not_ignored": "from config_merge import merge_config\nassert merge_config({'x':{'a':1}},{'x':None})=={'x':None}",
    "scalar_to_dictionary": "from config_merge import merge_config\nassert merge_config({'x':1},{'x':{'a':2}})=={'x':{'a':2}}",
    "base_not_aliased": "from config_merge import merge_config\na={'x':{'a':[]}}; result=merge_config(a,{}); result['x']['a'].append(1); assert a=={'x':{'a':[]}}",
    "override_not_aliased": "from config_merge import merge_config\nb={'x':[{'a':[]}]}; result=merge_config({},b); result['x'][0]['a'].append(1); assert b=={'x':[{'a':[]}]}",
    "both_inputs_unchanged": "from config_merge import merge_config\na={'x':{'a':1}}; b={'x':{'b':2}}; merge_config(a,b); assert a=={'x':{'a':1}} and b=={'x':{'b':2}}",
    "strict_dictionary_parameters": "from config_merge import merge_config\nexpect_error(TypeError,lambda:merge_config([],{}))\nexpect_error(TypeError,lambda:merge_config({},None))",
    "facade_deep_merge_and_legacy": "from settings import load_settings,service_name\nc=load_settings({'service':{'ports':[9000]}}); assert service_name(c)=='review'\nassert c['service']['ports']==[9000] and c['features']['audit'] is True",
    "facade_fresh_defaults_and_bad_empty_list": "from settings import load_settings\na=load_settings(); a['service']['ports'].append(9); assert load_settings()['service']['ports']==[8000]\nexpect_error(TypeError,lambda:load_settings([]))",
}, {"config_merge.py": '''
    from copy import deepcopy
    def merge_config(base,override):
        if not isinstance(base,dict) or not isinstance(override,dict):
            raise TypeError('dict required')
        result=deepcopy(base)
        for key,value in override.items():
            if isinstance(result.get(key),dict) and isinstance(value,dict):
                result[key]=merge_config(result[key],value)
            else:
                result[key]=deepcopy(value)
        return result
''', "settings.py": '''
    from config_merge import merge_config
    DEFAULT={'service':{'name':'review','ports':[8000]},'features':{'audit':True}}
    def load_settings(override=None):
        return merge_config(DEFAULT,{} if override is None else override)
    def service_name(config):
        return config['service']['name']
'''}, "配置输入被修改、列表误合并、深层别名、迁移未导入新模块、None语义错误"))

_R23 = """
实现内存TokenStore.issue(token,now,ttl)、consume(token,now)、count()。
token必须非空str否则TypeError（非str）或ValueError（空）；now/ttl必须type为int，bool不允许，否则统一TypeError。
now>=0且ttl>0，否则ValueError；consume同样校验now。有效区间[issue_now,issue_now+ttl)，到期点不可用。
consume返回bool：有效且尚未消费则True并删除，未知/已消费/已过期False；
过早now<issue_now返回False但保留，过期消费返回False且清理。
重复issue同token直接覆盖旧记录；各实例隔离；count返回当前记录个数，不读时钟也不自动过期。
只使用显式传入时间的整数，不访问系统时钟；无随机、网络或文件操作。
"""
CASES.append(case("B23", "内存令牌的半开有效期与一次消费", _R23, {
    "tokens.py": requested(_R23, '''
        class TokenStore:
            def __init__(self):
                self.records={}
            def issue(self,token,now,ttl):
                self.records[token]=(now,now+ttl)
            def consume(self,token,now):
                return token in self.records
            def count(self):
                return len(self.records)
    ''')}, "tokens.py", {
    "valid_at_issue_time": "from tokens import TokenStore\ns=TokenStore(); s.issue('t',10,5); assert s.consume('t',10) is True",
    "last_valid_tick": "from tokens import TokenStore\ns=TokenStore(); s.issue('t',10,5); assert s.consume('t',14) is True",
    "expiry_boundary_and_cleanup": "from tokens import TokenStore\ns=TokenStore(); s.issue('t',10,5); assert s.consume('t',15) is False and s.count()==0",
    "consume_only_once": "from tokens import TokenStore\ns=TokenStore(); s.issue('t',1,5); assert s.consume('t',2) is True\nassert s.consume('t',2) is False and s.count()==0",
    "too_early_keeps_token": "from tokens import TokenStore\ns=TokenStore(); s.issue('t',10,5); assert s.consume('t',9) is False and s.count()==1\nassert s.consume('t',10) is True",
    "unknown_is_false": "from tokens import TokenStore\ns=TokenStore(); assert s.consume('absent',0) is False and s.count()==0",
    "reissue_replaces_window": "from tokens import TokenStore\ns=TokenStore(); s.issue('t',10,5); s.issue('t',20,3); assert s.count()==1\nassert s.consume('t',14) is False\nassert s.consume('t',21) is True",
    "independent_instances": "from tokens import TokenStore\na,b=TokenStore(),TokenStore(); a.issue('t',0,1); assert b.consume('t',0) is False\nassert a.count()==1 and b.count()==0",
    "strict_time_types": "from tokens import TokenStore\ns=TokenStore(); expect_error(TypeError,lambda:s.issue('t',True,3))\nexpect_error(TypeError,lambda:s.issue('t',0,True))\nexpect_error(TypeError,lambda:s.consume('t',False))",
    "invalid_values_no_insertion": "from tokens import TokenStore\ns=TokenStore(); expect_error(ValueError,lambda:s.issue('',0,1))\nexpect_error(TypeError,lambda:s.issue(None,0,1))\nexpect_error(ValueError,lambda:s.issue('t',0,0))\nexpect_error(ValueError,lambda:s.issue('t',-1,2))\nassert s.count()==0",
}, {"tokens.py": '''
    class TokenStore:
        def __init__(self):
            self.records={}
        @staticmethod
        def _validate(token,now):
            if not isinstance(token,str) or type(now) is not int:
                raise TypeError('token/time type')
            if not token or now<0:
                raise ValueError('token/time value')
        def issue(self,token,now,ttl):
            self._validate(token,now)
            if type(ttl) is not int:
                raise TypeError('ttl type')
            if ttl<=0:
                raise ValueError('ttl value')
            self.records[token]=(now,now+ttl)
        def consume(self,token,now):
            self._validate(token,now)
            if token not in self.records:
                return False
            start,end=self.records[token]
            if now<start:
                return False
            del self.records[token]
            return now<end
        def count(self):
            return len(self.records)
'''}, "到期点差一错误、消费不删除、过早消费误删除、类级共享字典、bool时间"))

_R24 = r"""
实现 pairs.parse_pairs(text: str)->dict[str,str]，格式为以未转义';'分隔的key=value段，
每段第一个未转义'='分隔键值；后续未转义'='属于值。反斜杠只允许转义反斜杠、分号、等号，
转义后字符按字面保留；不trim任何空格。空文本返回{}；不允许空段（含末尾';'）、缺等号、空key、
重复解码后的key、未知转义、末尾孤立反斜杠，这些均ValueError；非str输入TypeError。
允许空value、Unicode键值；返回dict的键迭代顺序必须与输入段顺序一致。
保留raw_length(text)返回len(text)。不要用eval、网络、文件或进程。
"""
CASES.append(case("B24", "转义键值协议的单遍解析", _R24, {
    "pairs.py": requested(_R24, '''
        def raw_length(text):
            return len(text)
        def parse_pairs(text):
            return dict(part.split('=',1) for part in text.split(';'))
    ''')}, "pairs.py", {
    "basic_pairs_and_order": "from pairs import parse_pairs\nr=parse_pairs('b=2;a=1'); assert r=={'b':'2','a':'1'} and list(r)==['b','a']",
    "empty_text": "from pairs import parse_pairs\nassert parse_pairs('')=={}",
    "empty_value": "from pairs import parse_pairs\nassert parse_pairs('key=')=={'key':''}",
    "escaped_separators": r"from pairs import parse_pairs" + "\n" + r"assert parse_pairs(r'a\=b=x\;y')=={'a=b':'x;y'}",
    "escaped_backslash": r"from pairs import parse_pairs" + "\n" + r"assert parse_pairs(r'path=a\\b')=={'path':r'a\b'}",
    "extra_equals_in_value": "from pairs import parse_pairs\nassert parse_pairs('a=b=c')=={'a':'b=c'}",
    "spaces_and_unicode_preserved": "from pairs import parse_pairs\nassert parse_pairs(' 键 = 值 ')=={' 键 ':' 值 '}",
    "decoded_duplicate_key_rejected": r"from pairs import parse_pairs" + "\n" + r"expect_error(ValueError,lambda:parse_pairs(r'a\=b=1;a\=b=2'))",
    "malformed_segments": "from pairs import parse_pairs\nexpect_error(ValueError,lambda:parse_pairs('a=1;'))\nexpect_error(ValueError,lambda:parse_pairs('=1'))\nexpect_error(ValueError,lambda:parse_pairs('missing'))",
    "bad_escape_type_and_legacy": r"from pairs import parse_pairs,raw_length" + "\n" + r"expect_error(ValueError,lambda:parse_pairs(r'a=\q'))" + "\nexpect_error(ValueError,lambda:parse_pairs('a='+chr(92)))\nexpect_error(TypeError,lambda:parse_pairs(None))\nassert raw_length('中文')==2",
}, {"pairs.py": r'''
    def raw_length(text):
        return len(text)
    def parse_pairs(text):
        if not isinstance(text,str):
            raise TypeError('str required')
        if not text:
            return {}
        result={}
        key=[]
        value=[]
        has_equals=False
        escaped=False
        def finish():
            name=''.join(key)
            if not has_equals or not name or name in result:
                raise ValueError('invalid or duplicate key')
            result[name]=''.join(value)
        for char in text:
            if escaped:
                if char not in (chr(92),';','='):
                    raise ValueError('unknown escape')
                (value if has_equals else key).append(char)
                escaped=False
            elif char==chr(92):
                escaped=True
            elif char==';':
                finish()
                key=[]; value=[]; has_equals=False
            elif char=='=' and not has_equals:
                has_equals=True
            else:
                (value if has_equals else key).append(char)
        if escaped:
            raise ValueError('trailing escape')
        finish()
        return result
'''}, "直接split误切转义符、重复键静默覆盖、末尾空段吞掉、错误strip"))
