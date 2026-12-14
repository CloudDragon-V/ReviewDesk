"""三轮库存业务迭代：只向真实上一轮源码追加需求，永不注入参考实现。

调用 BUILDERS[0..2](previous_files) 获取生成输入与累计业务断言。
输入必须来自实际已完成的 B04 / 上一轮生成；本文件不调用 API、不运行源码。
"""

from textwrap import dedent


_ASSERT = '''\
def expect_error(error_type, operation):
    try:
        operation()
    except error_type:
        return
    raise AssertionError('expected configured exception')
'''


_I01 = """
在保留所有现有正确行为的前提下，新建reservations.py，提供
reserve_order(stock, reservations, key, cart)->dict，内部复用b04_stock.reserve计算扣减。
旧reserve(stock,cart)仍是纯函数，stock_count行为和公开签名都不得改变。
stock是非空字符串SKU到type is int且>=0的dict；cart是非空字符串SKU到type is int且>0的dict，允许空cart。
reservations是dict，初始为空或由本工作流产生的既有记录；key必须是非空str。
所有非法参数、未知SKU、缺货、同key不同cart均ValueError，失败时stock/reservations/cart完全不变。
新记录必须恰为{'key':key,'cart':cart的独立副本,'status':'reserved'}，按key存入reservations。
成功新建时原子地原位更新stock为扣减结果，并写入reservations；不能仅返回新stock而不更新调用方容器。
同key相同cart的重试必须返回原记录的独立深拷贝，不再扣库存；重试不能因已扣后库存不足而失败。
每次返回值都与reservations中记录及输入cart深度隔离，cart始终不变。不同传入容器实例互不影响。
records只有reserved/cancelled两种status（cancelled供后续迭代）；已cancelled的key不得被reserve_order复用，须ValueError。
只使用标准库及内存，不引入全局订单缓存、网络、真实文件写入、随机数或进程。
"""

_I02 = """
在上一轮真实源码上扩展reservations.py，新增cancel_reservation(stock,reservations,key)->dict。
保留b04_stock原有纯函数、stock_count以及reserve_order的全部业务契约，包括校验、幂等、原子失败与副本隔离。
取消只允许已存在key；非空str以外key、未知key、无效stock均ValueError且两个容器不变。
reservations由本工作流产生；对reserved记录，将其cart全部数量加回同名库存，再把status改为cancelled。
恢复前校验cart中所有SKU仍存在stock；任何缺失导致ValueError，不能部分恢复或先改status。
对已cancelled记录，重复取消直接返回相同记录的独立深拷贝，不重复恢复库存。
取消成功原位更新stock和reservations；记录字段仍恰为key/cart/status，cart和key不改。
返回值与记录深度隔离。reserve_order遇到已取消key，即使cart相同，也ValueError且不得扣减。
没有撤销“取消”的隐式行为；不同key、不同容器实例互不影响。仅标准库/内存，无外部I/O。
"""

_I03 = """
保留前两轮所有契约，在reservations.py新增reopen_reservation(stock,reservations,key)->dict，
并新建workflow.py，提供process_actions(stock,reservations,actions)->list[dict]。
reopen只接受已有非空字符串key，参数和stock校验同cancel；未知/非法key均ValueError，不改任何输入。
已cancelled记录须按原cart从当前stock重新全单扣减（复用b04_stock.reserve），成功状态变reserved。
任一SKU缺失或缺货均ValueError，stock/所有记录保持原样；已reserved记录重复reopen返回独立深拷贝且不再扣减。
reopen保留记录key/cart字段，所有成功返回值深度隔离；随后再次cancel仍正确恢复一次库存。
process_actions的actions必须为list，每项恰为{'op':'cancel'或'reopen','key':非空str}；其余形状/类型ValueError。
它按顺序调用上述生命周期接口，但整批必须原子：任一动作失败，调用方stock/reservations完全保持批次前状态。
全部成功才原位提交两个容器；actions及嵌套字典始终不变；空列表返回[]且不改状态。
返回列表每个元素是对应动作完成瞬间的独立深拷贝，不能被本批后续动作或调用方修改反向污染。
禁止执行字符串命令，禁止全局共享状态或外部I/O。旧reserve/stock_count/reserve_order/cancel全部保持。
"""


_CHECKS_I01 = {
    "I01_new_reservation_commits_atomically": '''
        from reservations import reserve_order
        stock={'a':5,'b':3}; records={}; cart={'a':2,'b':1}
        receipt=reserve_order(stock,records,'r1',cart)
        expected={'key':'r1','cart':{'a':2,'b':1},'status':'reserved'}
        assert receipt==expected and records=={'r1':expected}
        assert stock=={'a':3,'b':2} and cart=={'a':2,'b':1}
    ''',
    "I01_retry_does_not_require_remaining_capacity": '''
        from reservations import reserve_order
        stock={'a':2}; records={}
        first=reserve_order(stock,records,'r1',{'a':2})
        assert reserve_order(stock,records,'r1',{'a':2})==first
        assert stock=={'a':0} and len(records)==1
    ''',
    "I01_conflicting_cart_does_not_write": '''
        from copy import deepcopy
        from reservations import reserve_order
        stock={'a':5}; records={}; reserve_order(stock,records,'r1',{'a':1})
        before=deepcopy((stock,records))
        expect_error(ValueError,lambda:reserve_order(stock,records,'r1',{'a':2}))
        assert (stock,records)==before
    ''',
    "I01_receipt_and_cart_are_isolated": '''
        from reservations import reserve_order
        stock={'a':5}; records={}; cart={'a':1}
        receipt=reserve_order(stock,records,'r1',cart)
        receipt['cart']['a']=99; cart['a']=77
        assert records['r1']['cart']=={'a':1} and stock=={'a':4}
        repeated=reserve_order(stock,records,'r1',{'a':1}); repeated['cart']['a']=88
        assert records['r1']['cart']=={'a':1}
    ''',
    "I01_late_shortage_keeps_all_inputs": '''
        from reservations import reserve_order
        stock={'a':5,'b':1}; records={}; cart={'a':2,'b':2}
        expect_error(ValueError,lambda:reserve_order(stock,records,'r1',cart))
        assert stock=={'a':5,'b':1} and records=={} and cart=={'a':2,'b':2}
    ''',
    "I01_unknown_sku_is_atomic": '''
        from reservations import reserve_order
        stock={'a':5}; records={}
        expect_error(ValueError,lambda:reserve_order(stock,records,'r1',{'a':1,'absent':1}))
        assert stock=={'a':5} and records=={}
    ''',
    "I01_bool_quantity_and_stock_rejected": '''
        from reservations import reserve_order
        stock={'a':5}; records={}
        expect_error(ValueError,lambda:reserve_order(stock,records,'r1',{'a':True}))
        assert stock=={'a':5} and records=={}
        expect_error(ValueError,lambda:reserve_order({'a':True},records,'r1',{'a':1}))
        assert records=={}
    ''',
    "I01_empty_cart_is_valid": '''
        from reservations import reserve_order
        stock={'a':5}; records={}
        assert reserve_order(stock,records,'empty',{})=={'key':'empty','cart':{},'status':'reserved'}
        assert stock=={'a':5} and len(records)==1
    ''',
    "I01_container_instances_are_independent": '''
        from reservations import reserve_order
        s1,s2={'a':5},{'a':5}; r1,r2={},{}
        reserve_order(s1,r1,'same',{'a':2}); reserve_order(s2,r2,'same',{'a':1})
        assert s1=={'a':3} and s2=={'a':4}
        assert r1['same']['cart']=={'a':2} and r2['same']['cart']=={'a':1}
    ''',
    "I01_invalid_key_never_writes": '''
        from reservations import reserve_order
        stock={'a':5}; records={}
        expect_error(ValueError,lambda:reserve_order(stock,records,'',{'a':1}))
        expect_error(ValueError,lambda:reserve_order(stock,records,True,{'a':1}))
        assert stock=={'a':5} and records=={}
    ''',
}

_CHECKS_I02 = {
    "I02_cancel_restores_all_skus": '''
        from reservations import reserve_order,cancel_reservation
        stock={'a':5,'b':3}; records={}; reserve_order(stock,records,'r',{'a':2,'b':3})
        receipt=cancel_reservation(stock,records,'r')
        assert stock=={'a':5,'b':3}
        assert receipt=={'key':'r','cart':{'a':2,'b':3},'status':'cancelled'}
        assert records['r']==receipt
    ''',
    "I02_duplicate_cancel_does_not_restore_twice": '''
        from reservations import reserve_order,cancel_reservation
        stock={'a':5}; records={}; reserve_order(stock,records,'r',{'a':2})
        first=cancel_reservation(stock,records,'r')
        assert cancel_reservation(stock,records,'r')==first and stock=={'a':5}
    ''',
    "I02_reserve_cannot_reuse_cancelled_key": '''
        from copy import deepcopy
        from reservations import reserve_order,cancel_reservation
        stock={'a':5}; records={}; reserve_order(stock,records,'r',{'a':2}); cancel_reservation(stock,records,'r')
        before=deepcopy((stock,records))
        expect_error(ValueError,lambda:reserve_order(stock,records,'r',{'a':2}))
        assert (stock,records)==before
    ''',
    "I02_unknown_cancel_is_atomic": '''
        from reservations import cancel_reservation
        stock={'a':5}; records={}
        expect_error(ValueError,lambda:cancel_reservation(stock,records,'missing'))
        assert stock=={'a':5} and records=={}
    ''',
    "I02_returned_cancel_receipt_is_detached": '''
        from reservations import reserve_order,cancel_reservation
        stock={'a':5}; records={}; reserve_order(stock,records,'r',{'a':2})
        receipt=cancel_reservation(stock,records,'r'); receipt['cart']['a']=900; receipt['status']='changed'
        assert records['r']=={'key':'r','cart':{'a':2},'status':'cancelled'}
        assert stock=={'a':5}
    ''',
    "I02_missing_sku_no_partial_restock": '''
        from copy import deepcopy
        from reservations import reserve_order,cancel_reservation
        stock={'a':5,'b':3}; records={}; reserve_order(stock,records,'r',{'a':1,'b':1}); del stock['b']
        before=deepcopy((stock,records))
        expect_error(ValueError,lambda:cancel_reservation(stock,records,'r'))
        assert (stock,records)==before
    ''',
    "I02_unrelated_inventory_and_order_untouched": '''
        from copy import deepcopy
        from reservations import reserve_order,cancel_reservation
        stock={'a':5,'b':5,'other':8}; records={}
        reserve_order(stock,records,'a-order',{'a':2}); reserve_order(stock,records,'b-order',{'b':3})
        other=deepcopy(records['b-order']); cancel_reservation(stock,records,'a-order')
        assert stock=={'a':5,'b':2,'other':8} and records['b-order']==other
    ''',
    "I02_restored_stock_is_available_to_new_order": '''
        from reservations import reserve_order,cancel_reservation
        stock={'a':2}; records={}; reserve_order(stock,records,'old',{'a':2}); cancel_reservation(stock,records,'old')
        reserve_order(stock,records,'new',{'a':2})
        assert stock=={'a':0} and records['old']['status']=='cancelled' and records['new']['status']=='reserved'
    ''',
    "I02_bad_key_or_stock_preserves_records": '''
        from copy import deepcopy
        from reservations import reserve_order,cancel_reservation
        stock={'a':5}; records={}; reserve_order(stock,records,'r',{'a':1}); before=deepcopy(records)
        expect_error(ValueError,lambda:cancel_reservation(stock,records,''))
        expect_error(ValueError,lambda:cancel_reservation(stock,records,1))
        expect_error(ValueError,lambda:cancel_reservation({'a':True},records,'r'))
        assert records==before and stock=={'a':4}
    ''',
    "I02_empty_reservation_cancelled_without_stock_change": '''
        from reservations import reserve_order,cancel_reservation
        stock={'a':5}; records={}; reserve_order(stock,records,'empty',{})
        assert cancel_reservation(stock,records,'empty')=={'key':'empty','cart':{},'status':'cancelled'}
        assert stock=={'a':5}
    ''',
}

_CHECKS_I03 = {
    "I03_reopen_reacquires_original_cart": '''
        from reservations import reserve_order,cancel_reservation,reopen_reservation
        stock={'a':5}; records={}; reserve_order(stock,records,'r',{'a':2}); cancel_reservation(stock,records,'r')
        assert reopen_reservation(stock,records,'r')=={'key':'r','cart':{'a':2},'status':'reserved'}
        assert stock=={'a':3}
    ''',
    "I03_repeated_reopen_is_idempotent": '''
        from reservations import reserve_order,reopen_reservation
        stock={'a':2}; records={}; first=reserve_order(stock,records,'r',{'a':2})
        assert reopen_reservation(stock,records,'r')==first and stock=={'a':0}
    ''',
    "I03_shortage_reopen_is_atomic": '''
        from copy import deepcopy
        from reservations import reserve_order,cancel_reservation,reopen_reservation
        stock={'a':2,'b':1}; records={}; reserve_order(stock,records,'r',{'a':2,'b':1}); cancel_reservation(stock,records,'r')
        reserve_order(stock,records,'other',{'b':1}); before=deepcopy((stock,records))
        expect_error(ValueError,lambda:reopen_reservation(stock,records,'r'))
        assert (stock,records)==before
    ''',
    "I03_unknown_and_invalid_key": '''
        from reservations import reopen_reservation
        stock={'a':3}; records={}
        expect_error(ValueError,lambda:reopen_reservation(stock,records,'missing'))
        expect_error(ValueError,lambda:reopen_reservation(stock,records,None))
        assert stock=={'a':3} and records=={}
    ''',
    "I03_cancel_reopen_cancel_conserves_inventory": '''
        from reservations import reserve_order,cancel_reservation,reopen_reservation
        stock={'a':5}; records={}; reserve_order(stock,records,'r',{'a':2})
        cancel_reservation(stock,records,'r'); reopen_reservation(stock,records,'r'); cancel_reservation(stock,records,'r')
        assert stock=={'a':5} and records['r']['status']=='cancelled'
    ''',
    "I03_batch_last_failure_rolls_back_every_action": '''
        from copy import deepcopy
        from reservations import reserve_order,cancel_reservation
        from workflow import process_actions
        stock={'a':2}; records={}; reserve_order(stock,records,'big',{'a':2}); cancel_reservation(stock,records,'big')
        reserve_order(stock,records,'small',{'a':1}); stock['a']=0
        actions=[{'op':'cancel','key':'small'},{'op':'reopen','key':'big'}]; before=deepcopy((stock,records,actions))
        expect_error(ValueError,lambda:process_actions(stock,records,actions))
        assert (stock,records,actions)==before
    ''',
    "I03_batch_returns_distinct_historical_snapshots": '''
        from reservations import reserve_order
        from workflow import process_actions
        stock={'a':3}; records={}; reserve_order(stock,records,'r',{'a':1})
        actions=[{'op':'cancel','key':'r'},{'op':'reopen','key':'r'},{'op':'cancel','key':'r'}]
        result=process_actions(stock,records,actions)
        assert [r['status'] for r in result]==['cancelled','reserved','cancelled'] and stock=={'a':3}
        result[0]['cart']['a']=99
        assert result[1]['cart']=={'a':1} and records['r']['cart']=={'a':1}
        assert actions==[{'op':'cancel','key':'r'},{'op':'reopen','key':'r'},{'op':'cancel','key':'r'}]
    ''',
    "I03_empty_batch_preserves_state": '''
        from workflow import process_actions
        stock={'a':3}; records={}; assert process_actions(stock,records,[])==[]
        assert stock=={'a':3} and records=={}
    ''',
    "I03_bad_later_action_rolls_back": '''
        from copy import deepcopy
        from reservations import reserve_order
        from workflow import process_actions
        stock={'a':3}; records={}; reserve_order(stock,records,'r',{'a':1}); before=deepcopy((stock,records))
        expect_error(ValueError,lambda:process_actions(stock,records,[{'op':'cancel','key':'r'},{'op':'delete','key':'r'}]))
        expect_error(ValueError,lambda:process_actions(stock,records,[{'op':'cancel','key':'r','extra':1}]))
        expect_error(ValueError,lambda:process_actions(stock,records,()))
        assert (stock,records)==before
    ''',
    "I03_reopen_receipt_and_legacy_function": '''
        from b04_stock import reserve,stock_count
        from reservations import reserve_order,cancel_reservation,reopen_reservation
        stock={'a':5}; records={}; reserve_order(stock,records,'r',{'a':1}); cancel_reservation(stock,records,'r')
        result=reopen_reservation(stock,records,'r'); result['cart']['a']=99
        assert records['r']['cart']=={'a':1}
        assert reserve(stock,{'a':1})=={'a':3} and stock=={'a':4} and stock_count(stock)==4
    ''',
}


def _build(previous_files, number):
    """拷贝真实源码映射，仅在既有活动文件末尾追加本轮需求。"""
    from generation_business_cases_a import CASES as base_cases

    if not isinstance(previous_files, dict) or "b04_stock.py" not in previous_files:
        raise ValueError("previous_files必须包含真实上一轮b04_stock.py源码")
    if not all(isinstance(path, str) and isinstance(content, str) for path, content in previous_files.items()):
        raise ValueError("源码映射必须使用字符串路径和内容")
    requirements = (_I01, _I02, _I03)
    additions = (_CHECKS_I01, _CHECKS_I02, _CHECKS_I03)
    titles = ("原子库存预订与幂等键", "取消预订并恢复库存", "恢复预订与多动作原子提交")
    files = dict(previous_files)
    requirement = dedent(requirements[number - 1]).strip()
    block = "\n##\n" + "\n".join("# " + line for line in requirement.splitlines()) + "\n##\n"
    files["b04_stock.py"] += block
    baseline = next(item for item in base_cases if item["id"] == "B04")
    checks = dict(baseline["checks"])
    for stage in additions[:number]:
        checks.update({name: _ASSERT + dedent(code).lstrip("\n") for name, code in stage.items()})
    return {"id": f"I{number:02d}", "title": titles[number - 1], "files": files,
            "active_path": "b04_stock.py", "requirement_summary": requirement, "checks": checks,
            "risk": "上一轮正确行为回归、幂等重复扣减/补货、深拷贝隔离、跨模块遗漏与原子提交失败"}


def build_reservation(previous_files):
    """I01：以实际B04生成结果为输入，累计9项旧检查及10项新检查。"""
    return _build(previous_files, 1)


def build_cancellation(previous_files):
    """I02：以实际I01生成结果为输入，累计29项检查。"""
    return _build(previous_files, 2)


def build_reopening(previous_files):
    """I03：以实际I02生成结果为输入，累计39项检查。"""
    return _build(previous_files, 3)


BUILDERS = (build_reservation, build_cancellation, build_reopening)
