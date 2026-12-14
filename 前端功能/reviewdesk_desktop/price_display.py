"""Display cloud estimates without conflating unpriced models with free calls."""

UNKNOWN_PRICE = '模型单价未知，费用以服务商账单为准'


def receipt_cost(usage):
    for currency, key in (('USD ', 'estimated_cost_usd'), ('¥', 'estimated_cost_cny')):
        value = usage.get(key)
        if value not in (None, '', '未知'):
            return f'估算 {currency}{value}'
    return UNKNOWN_PRICE
