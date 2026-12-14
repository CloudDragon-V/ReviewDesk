"""冻结的纯离线持续负载：10段各100次操作；只通过run_checks执行待测源码。

测试及独立预期状态机先于读取I03实际源码编写。参考实现只用于self-check，
不得作为实际模型代码。金额仅为固定单价乘库存的派生估值不变式，不声称验证支付。
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time

from run_generation_business_checks import run_checks


ROOT = Path(__file__).resolve().parents[2]
VERIFICATION = ROOT / '其它/verification/generation_business_iterations_20261206'
CONTRACTS = VERIFICATION / 'frozen_contracts_and_checks.json'
REFERENCE = VERIFICATION / 'reference'


# 此状态机完全由I01/I02/I03公开契约推导，未使用任何I03模型源码。
# 它只返回新状态，不调用待测函数；实际状态与预期状态始终为独立容器。
ORACLE_AND_DRIVER = r'''
from copy import deepcopy
import json
from b04_stock import reserve as actual_pure_reserve, stock_count
from reservations import reserve_order, cancel_reservation, reopen_reservation
from workflow import process_actions

def validate_stock(stock):
    if not isinstance(stock,dict) or any(not isinstance(k,str) or not k or type(v) is not int or v<0 for k,v in stock.items()):
        raise ValueError('stock')

def validate_key(key):
    if not isinstance(key,str) or not key:
        raise ValueError('key')

def validate_cart(cart):
    if not isinstance(cart,dict) or any(not isinstance(k,str) or not k or type(v) is not int or v<=0 for k,v in cart.items()):
        raise ValueError('cart')

def expected_step(stock, records, operation):
    # 以声明式状态差额推导库存；不复用待测reserve/生命周期接口。
    kind=operation['kind']
    validate_stock(stock)
    new_records=deepcopy(records)
    new_stock=dict(stock)
    if kind=='batch':
        actions=operation['actions']
        if not isinstance(actions,list): raise ValueError('actions')
        receipts=[]
        for action in actions:
            if not isinstance(action,dict) or set(action)!={'op','key'} or action['op'] not in ('cancel','reopen'):
                raise ValueError('action')
            validate_key(action['key'])
            new_stock,new_records,receipt=expected_step(new_stock,new_records,{'kind':action['op'],'key':action['key']})
            receipts.append(deepcopy(receipt))
        return new_stock,new_records,receipts
    if kind=='pure':
        cart=operation['cart']
        validate_cart(cart)
        if any(k not in stock or n>stock[k] for k,n in cart.items()): raise ValueError('shortage')
        output={k:n-cart.get(k,0) for k,n in stock.items()}
        return new_stock,new_records,output
    key=operation['key']
    validate_key(key)
    if kind=='reserve':
        cart=operation['cart']
        validate_cart(cart)
        if key in records:
            if records[key]['status']!='reserved' or records[key]['cart']!=cart: raise ValueError('conflict')
            return new_stock,new_records,deepcopy(records[key])
        if any(k not in stock or n>stock[k] for k,n in cart.items()): raise ValueError('shortage')
        new_stock={k:n-cart.get(k,0) for k,n in stock.items()}
        new_records[key]={'key':key,'cart':dict(cart),'status':'reserved'}
    else:
        if key not in records: raise ValueError('missing')
        record=records[key]
        cart=record['cart']
        if kind=='cancel' and record['status']=='reserved':
            if any(k not in stock for k in cart): raise ValueError('missing SKU')
            new_stock={k:n+cart.get(k,0) for k,n in stock.items()}
            new_records[key]['status']='cancelled'
        elif kind=='reopen' and record['status']=='cancelled':
            if any(k not in stock or n>stock[k] for k,n in cart.items()): raise ValueError('shortage')
            new_stock={k:n-cart.get(k,0) for k,n in stock.items()}
            new_records[key]['status']='reserved'
        elif kind not in ('cancel','reopen'):
            raise ValueError('unknown operation')
    return new_stock,new_records,deepcopy(new_records[key])

def dispatch(stock, records, operation):
    kind=operation['kind']
    if kind=='reserve': return reserve_order(stock,records,operation['key'],operation['cart'])
    if kind=='cancel': return cancel_reservation(stock,records,operation['key'])
    if kind=='reopen': return reopen_reservation(stock,records,operation['key'])
    if kind=='batch': return process_actions(stock,records,operation['actions'])
    if kind=='pure': return actual_pure_reserve(stock,operation['cart'])
    raise AssertionError('unplanned operation')

def assert_state_invariants(initial, stock, records):
    assert set(stock)==set(initial), 'SKU set drifted'
    assert all(type(q) is int and q>=0 for q in stock.values()), 'invalid quantity'
    held={sku:0 for sku in initial}
    for key,record in records.items():
        assert set(record)=={'key','cart','status'} and record['key']==key
        assert record['status'] in ('reserved','cancelled')
        if record['status']=='reserved':
            for sku,qty in record['cart'].items(): held[sku]+=qty
    assert all(stock[sku]+held[sku]==qty for sku,qty in initial.items()), 'per-SKU conservation'
    assert sum(stock.values())+sum(held.values())==sum(initial.values()), 'quantity conservation'
    prices={'a':199,'b':250,'c':101,'spare':17}
    assert sum((stock[sku]+held[sku])*prices[sku] for sku in initial)==sum(q*prices[sku] for sku,q in initial.items()), 'derived cent valuation conservation'
    assert stock_count(stock)==sum(stock.values()), 'legacy stock_count regression'

def exercise(initial_stocks, operations):
    actual=[{'stock':dict(s),'records':{}} for s in initial_stocks]
    expected=deepcopy(actual)
    succeeded=rejected=0
    kinds={}
    for index, frozen_operation in enumerate(operations,1):
        operation=deepcopy(frozen_operation)
        tenant=operation['tenant']
        old_actual=deepcopy(actual)
        old_operation=deepcopy(operation)
        kinds[operation['kind']]=kinds.get(operation['kind'],0)+1
        expected_error=False
        try:
            next_stock,next_records,expected_return=expected_step(expected[tenant]['stock'],expected[tenant]['records'],operation)
        except ValueError:
            expected_error=True
        actual_error=False
        try:
            returned=dispatch(actual[tenant]['stock'],actual[tenant]['records'],operation)
        except ValueError:
            actual_error=True
        finally:
            print('WORKLOAD_OPERATION',index,'expected_rejection' if expected_error else 'expected_success')
        assert actual_error==expected_error, ('exception mismatch',index,operation)
        assert operation==old_operation, ('input cart/actions changed',index)
        if expected_error:
            rejected+=1
            assert actual==old_actual, ('failure partially committed',index)
        else:
            succeeded+=1
            assert returned==expected_return, ('receipt differs',index,returned,expected_return)
            expected[tenant]={'stock':next_stock,'records':next_records}
            assert actual==expected, ('state differs after success',index)
            # 破坏返回值，确保记录、其它历史回执和原cart/actions没有别名。
            if operation['kind']=='pure':
                returned['a']=-999
            else:
                receipts=returned if isinstance(returned,list) else [returned]
                for position,receipt in enumerate(receipts):
                    snapshots=deepcopy(receipts)
                    receipt['cart']['return_probe']=999
                    receipt['key']='return_changed'
                    receipt['status']='return_changed'
                    assert all(other==snapshots[j] for j,other in enumerate(receipts) if j!=position), ('batch receipts aliased',index)
            assert actual==expected, ('return value aliases live state',index)
            assert operation==old_operation, ('return value aliases input',index)
            if operation['kind']=='reserve':
                operation['cart']['caller_probe']=999
                assert actual==expected, ('input cart aliases saved record',index)
        assert actual==expected, ('state mismatch',index)
        for group, initial in zip(actual,initial_stocks):
            assert_state_invariants(initial,group['stock'],group['records'])
    assert len(operations)==100
    assert all(group['stock']==initial for group,initial in zip(actual,initial_stocks)), 'final inventory not fully restored'
    assert all(record['status']=='cancelled' for group in actual for record in group['records'].values())
    print('WORKLOAD_DONE',json.dumps({'operations':len(operations),'expected_success':succeeded,'expected_rejection':rejected,'kinds':kinds},sort_keys=True))
'''


def make_segment(number: int) -> tuple[list[dict], list[dict]]:
    """固定25步生命周期循环四次，两个独立租户复用同名key以检验隔离。"""
    initial=[{'a':12+number%3+t,'b':9+number%2,'c':6,'spare':5} for t in range(2)]
    operations=[]
    for cycle in range(4):
        tenant=cycle%2
        key=f'order-{cycle//2}'
        blocker=f'blocker-{cycle//2}'
        consumer=f'consumer-{cycle//2}'
        missing=f'missing-{cycle//2}'
        qty=1+(number+cycle)%3
        cart={'a':qty,'b':1}
        invalid=[True,0,-1,1.5][(number+cycle)%4]
        malformed=[{'op':'delete','key':key}, {'op':'cancel','key':key,'extra':1},
                   {'op':'reopen','key':True}, {'op':'cancel'}][(number+cycle)%4]
        steps=[
            {'kind':'reserve','key':key,'cart':dict(cart)},
            {'kind':'reserve','key':key,'cart':dict(cart)},
            {'kind':'reserve','key':key,'cart':{'a':qty+1,'b':1}},
            {'kind':'reopen','key':key},
            {'kind':'cancel','key':key},
            {'kind':'cancel','key':key},
            {'kind':'reserve','key':key,'cart':dict(cart)},
            {'kind':'reopen','key':key},
            {'kind':'batch','actions':[{'op':'cancel','key':key},{'op':'reopen','key':key},{'op':'cancel','key':key}]},
            {'kind':'reopen','key':key},
            {'kind':'reserve','key':blocker,'cart':{'a':initial[tenant]['a']-qty}},
            {'kind':'cancel','key':key},
            {'kind':'reserve','key':consumer,'cart':{'a':qty}},
            {'kind':'reopen','key':key},
            {'kind':'batch','actions':[{'op':'cancel','key':consumer},{'op':'reopen','key':key},{'op':'reopen','key':missing}]},
            {'kind':'batch','actions':[{'op':'cancel','key':consumer},{'op':'reopen','key':key}]},
            {'kind':'batch','actions':[{'op':'cancel','key':key},malformed]},
            {'kind':'batch','actions':[{'op':'cancel','key':key},{'op':'reopen','key':key}]},
            {'kind':'reserve','key':'unknown-'+key,'cart':{'b':1,'unknown_sku':1}},
            {'kind':'reserve','key':'invalid-'+key,'cart':{'a':invalid}},
            {'kind':'cancel','key':missing},
            {'kind':'cancel','key':key},
            {'kind':'cancel','key':blocker},
            {'kind':'batch','actions':[]},
            {'kind':'pure','cart':{'c':1}},
        ]
        operations.extend(dict(step,tenant=tenant) for step in steps)
    assert len(operations)==100
    return initial,operations


def build_checks() -> dict[str,str]:
    checks={}
    for number in range(10):
        stocks,operations=make_segment(number)
        checks[f'WORKLOAD_{number+1:02}_100_operations']=ORACLE_AND_DRIVER+f'\nexercise({stocks!r},{operations!r})\n'
    return checks


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_sources(arguments) -> dict[str,str]:
    """此函数仅在冻结测试记录写入后调用，不把参考实现当实际结果。"""
    if arguments.after_json:
        revision=json.loads(arguments.after_json.read_text(encoding='utf-8'))
        return {item['path']:item['content'] for item in revision['sources']}
    directory=REFERENCE if arguments.self_check else arguments.source_dir
    return {path.relative_to(directory).as_posix():path.read_text(encoding='utf-8')
            for path in sorted(directory.rglob('*.py'))}


def main() -> int:
    parser=argparse.ArgumentParser(description=__doc__)
    selector=parser.add_mutually_exclusive_group(required=True)
    selector.add_argument('--self-check',action='store_true',help='只运行独立reference，不读取真实I03结果')
    selector.add_argument('--source-dir',type=Path,help='实际生成源码目录')
    selector.add_argument('--after-json',type=Path,help='实际已保存版本after.json')
    parser.add_argument('--output-root',type=Path,required=True,help='结果写入此目录的workload_summary.json')
    args=parser.parse_args()
    output=args.output_root.resolve()
    output.mkdir(parents=True,exist_ok=True)
    result_path=output/'workload_summary.json'
    frozen_path=output/'workload_frozen.json'
    if result_path.exists() or frozen_path.exists():
        parser.error('workload结果或冻结记录已存在，请指定新目录，禁止覆盖证据。')
    contract_bytes=CONTRACTS.read_bytes()
    contract_data=json.loads(contract_bytes)
    assert [entry['id'] for entry in contract_data]==['I01','I02','I03']
    checks=build_checks()
    check_bytes=json.dumps(checks,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode('utf-8')
    frozen={
        'frozen_before_reading_target':True,
        'frozen_at':datetime.now(timezone.utc).isoformat(),
        'contract_sha256':sha(contract_bytes),
        'workload_script_sha256':sha(Path(__file__).read_bytes()),
        'checks_sha256':sha(check_bytes),
        'operations_planned':1000,'checks_planned':10,
        'reference_state_machine':'ORACLE_AND_DRIVER.expected_step，按公开契约独立纯状态转换，不调用待测函数',
        'operation_unit':'一次公开业务命令；batch中内部动作不重复计入1000，stock_count状态读取不计入',
        'valuation_scope':'固定分价仅验证库存与预订数量的派生估值守恒，不是支付业务或费用测试',
        'checks':checks,
    }
    frozen_path.write_text(json.dumps(frozen,ensure_ascii=False,indent=2),encoding='utf-8')
    # 首次读取目标源码发生在冻结记录之后；所有目标代码只由run_checks执行。
    files=read_sources(args)
    started=time.perf_counter()
    result=run_checks(files,checks,timeout=20)
    operations_executed=expected_success=expected_rejection=completed_segments=0
    for entry in result['checks']:
        for line in entry.get('stdout','').splitlines():
            if line.startswith('WORKLOAD_OPERATION '):
                operations_executed+=1
                expected_success+=line.endswith('expected_success')
                expected_rejection+=line.endswith('expected_rejection')
            elif line.startswith('WORKLOAD_DONE '):
                completed_segments+=1
    summary={
        'mode':'reference_selfcheck' if args.self_check else 'actual_generated_source',
        'passed':bool(result['passed'] and operations_executed==1000 and completed_segments==10),
        'network_calls':0,'model_requests':0,'estimated_cost_cny':'0',
        'checks':result['checks'],'checks_planned':10,
        'checks_passed':sum(entry['passed'] for entry in result['checks']),
        'checks_failed':sum(not entry['passed'] for entry in result['checks']),
        'operations_planned':1000,'operations_executed':operations_executed,
        'operations_executed_is_lower_bound':any(entry.get('error_type') in {'TimeoutExpired','ChildProcessError'} for entry in result['checks']),
        'operations_expected_success':expected_success,'operations_expected_rejection':expected_rejection,
        'completed_segments':completed_segments,'audit':result['audit'],
        'failure_kind':result.get('failure_kind',''),
        'seconds':round(time.perf_counter()-started,3),
        'source_sha256':{name:sha(text.encode('utf-8')) for name,text in files.items()},
        'workload_script_sha256':frozen['workload_script_sha256'],'checks_sha256':frozen['checks_sha256'],
        'contract_sha256':frozen['contract_sha256'],
        'scope':'离线持续内存业务负载，10个独立进程各100操作；不新增模型调用，不改原冻结oracle，不等同压测吞吐量或OS沙箱验收。',
        'protection':result.get('protection',''),
    }
    result_path.write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({key:summary[key] for key in ('mode','passed','checks_passed','checks_failed','operations_executed','operations_expected_success','operations_expected_rejection','seconds','workload_script_sha256','checks_sha256')},ensure_ascii=False))
    print(str(result_path))
    return 0 if summary['passed'] else 1


if __name__=='__main__':
    raise SystemExit(main())
