"""Opt-in synthetic OpenAI verification with a persistent ten-dollar reservation ledger.

Never accepts user source or a key on the command line. Credentials stay in memory;
neither HTTP error bodies nor returned model text are printed or saved.
"""
import argparse
from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
import urllib.error
import urllib.request

from reviewdesk.generation_workflow import INSTRUCTIONS, OUTPUT_TOKENS
from reviewdesk.openai_api import BASE_URL, OPENAI_MODELS, estimate_cost_usd, parse_usage, response_payload
from reviewdesk.storage import CredentialStore


EVIDENCE = Path(__file__).resolve().parents[1] / 'evaluation' / 'v06-fix4'
SOURCE = 'def double(value):\n    ## 返回 value 的两倍。 ##\n    pass\n'
CONTEXT = json.dumps({'requirements': [{'path': 'main.py', 'text': '返回 value 的两倍。'}],
                      'files': {'main.py': SOURCE}}, ensure_ascii=False)


def classify_error(body: bytes) -> dict:
    """Retain only fixed diagnostic classes; reject remote text as diagnostic output."""
    try:
        error = json.loads(body).get('error', {})
        if not isinstance(error, dict):
            return {'reason': 'unclassified'}
        message = str(error.get('message', '')).lower()
        parameter = error.get('param')
        result = {'reason': 'unclassified', 'param': parameter if parameter in
                  {'input', 'text.format', 'text.format.type', 'reasoning.effort', 'model', 'max_output_tokens'} else None}
        if 'json' in message and ('input' in message or 'messages' in message) and ('must' in message or 'contain' in message):
            result['reason'] = 'json_mode_requires_json_in_input'
        elif 'unsupported' in message:
            result['reason'] = 'unsupported_parameter_or_value'
        elif error.get('code') == 'model_not_found':
            result['reason'] = 'model_not_found'
        return result
    except (ValueError, TypeError):
        return {'reason': 'unclassified'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--phase', choices=('models', 'baseline', 'fixed'), required=True)
    parser.add_argument('--model', choices=OPENAI_MODELS, default='gpt-6-astra')
    args = parser.parse_args()
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    report = {'phase': args.phase, 'model': args.model, 'checked_at': datetime.now(timezone.utc).isoformat(),
              'synthetic_only': True, 'automatic_retry': False}
    key = CredentialStore('ReviewDesk/OpenAI').get_key()
    if not key:
        raise SystemExit('No saved OpenAI credential; no network request sent.')
    payload = None
    if args.phase != 'models':
        payload = response_payload(INSTRUCTIONS, CONTEXT, args.model, OUTPUT_TOKENS, json_output=True)
        if args.phase == 'baseline':
            # Reproduce the exact former transport shape independently of source edits.
            payload['instructions'], payload['input'] = INSTRUCTIONS, CONTEXT
        report['input_contains_json_word'] = 'json' in json.dumps(payload['input'], ensure_ascii=False).lower()
        serialized = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        reservation = estimate_cost_usd(args.model, len(serialized), OUTPUT_TOKENS, peak=True)
        ledger_path = EVIDENCE / 'live-api-budget.json'
        ledger = json.loads(ledger_path.read_text(encoding='utf-8')) if ledger_path.exists() else {'limit_usd': '10', 'requests': []}
        spent = sum((Decimal(item['reserved_usd']) for item in ledger['requests']), Decimal(0))
        if spent + reservation > Decimal(ledger['limit_usd']):
            raise SystemExit('Ten-dollar reservation ceiling reached; request was not sent.')
        ledger['requests'].append({'phase': args.phase, 'model': args.model, 'reserved_usd': str(reservation),
                                   'time': report['checked_at']})
        ledger_path.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding='utf-8')
        report['reserved_usd'] = str(reservation)
    request = urllib.request.Request(BASE_URL + ('/models' if payload is None else '/responses'),
        data=None if payload is None else json.dumps(payload, ensure_ascii=False).encode('utf-8'),
        headers={'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json', 'User-Agent': 'ReviewDesk'})
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            data = json.loads(response.read(2_000_001))
            report['http_status'] = response.status
        if payload is None:
            models = {row.get('id') for row in data.get('data', []) if isinstance(row, dict)}
            report['supported_model_access'] = {model: model in models for model in OPENAI_MODELS}
        else:
            report['response_status'] = data.get('status') if data.get('status') in {'completed','incomplete','failed'} else 'unknown'
            usage = parse_usage(data.get('usage'), args.model)
            report['usage'] = {name: getattr(usage, name) for name in
                ('actual','prompt_tokens','completion_tokens','estimated_cost_usd')}
            parts = [part.get('text', '') for item in data.get('output', []) if item.get('type') == 'message'
                     for part in item.get('content', []) if part.get('type') == 'output_text']
            try:
                answer = json.loads(''.join(parts))
                edits = answer.get('edits', [])
                result = SOURCE
                valid = bool(edits)
                for edit in edits:
                    old, new = edit.get('old'), edit.get('new')
                    if edit.get('path') != 'main.py' or not isinstance(old,str) or not old or result.count(old) != 1 or not isinstance(new,str):
                        valid = False
                        break
                    result = result.replace(old, new, 1)
                if valid:
                    compile(result, 'main.py', 'exec')
                report['valid_synthetic_patch'] = valid and '##' not in result
            except (ValueError, TypeError, AttributeError, SyntaxError):
                report['valid_synthetic_patch'] = False
    except urllib.error.HTTPError as error:
        report['http_status'] = error.code
        try:
            report['error'] = classify_error(error.read(32768))
        finally:
            error.close()
        report['usage'] = {'actual': False, 'note': 'No usage receipt; not treated as zero billed cost.'}
    except Exception as error:
        # Exception messages could contain a request or credential. Keep type only.
        report['transport_error_type'] = type(error).__name__
    finally:
        key = None
    destination = EVIDENCE / f'live-{args.phase}-{args.model}.json'
    destination.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False))


if __name__ == '__main__':
    main()
