"""Pixel pond rules compatible with the web workbench and its saved rounds."""

from collections.abc import Callable
from math import floor
from random import random as _random

# Ported from web/src/fishing.js. IDs address both the save and the original PNG.
QUALITIES: tuple[dict, ...] = (
    {'id': 'common', 'name': '普通', 'weight': 40, 'color': '#587065'},
    {'id': 'uncommon', 'name': '优良', 'weight': 28, 'color': '#38744d'},
    {'id': 'rare', 'name': '稀有', 'weight': 18, 'color': '#2d6f9d'},
    {'id': 'epic', 'name': '史诗', 'weight': 10, 'color': '#845396'},
    {'id': 'legendary', 'name': '传说', 'weight': 4, 'color': '#a35924'},
)
# Stable ID, display name, category, size range in cm, notebook text.
_PAGES = {
    'common': (
        ('crucian', '河鲫', '游鱼', 9, 28, '浮漂轻轻点了三下，它才肯露面。'),
        ('grass-carp', '草鱼', '游鱼', 22, 68, '嘴边还挂着半截水草。'),
        ('white-minnow', '白条', '游鱼', 6, 17, '离水的一瞬闪过一道银线。'),
        ('pond-loach', '泥鳅', '游鱼', 7, 18, '从手心滑走之前，先量量身长。'),
        ('wheat-fish', '麦穗鱼', '游鱼', 3, 9, '比芦苇梢上的一片叶子还短。'),
        ('common-carp', '青背鲤', '游鱼', 18, 55, '翻身时，鳞片排成一列小瓦。'),
        ('bream', '团头鲂', '游鱼', 15, 42, '扁圆的身子正好挡住浮漂。'),
        ('sharpbelly', '翘嘴鲌', '游鱼', 16, 46, '嘴角朝上，像还有话没说完。'),
        ('rice-fish', '稻田青鳉', '游鱼', 2, 4, '装着露水的稻叶是它的遮阳棚。'),
        ('rosy-barb', '胭脂鳑鲏', '游鱼', 3, 8, '腮边抹了一点淡淡的红。'),
        ('goby', '石缝虾虎', '游鱼', 4, 12, '石头翻过来，它还牢牢贴着。'),
        ('yellow-catfish', '黄颡鱼', '游鱼', 8, 25, '几根长须先于脑袋钻出水面。'),
        ('black-carp', '塘口青鱼', '游鱼', 26, 73, '它一甩尾，塘口就多了一圈浪。'),
        ('silver-carp', '白鲢', '游鱼', 24, 60, '跃出水面时像丢起来的一把折扇。'),
        ('sand-gudgeon', '沙底棒花鱼', '游鱼', 5, 13, '背上的花点和沙砾融在一起。'),
        ('stone-loach', '花斑条鳅', '游鱼', 5, 14, '斑点一直排到尾巴尖。'),
        ('green-shrimp', '河青虾', '水族', 3, 9, '它把两根长须当成了探路杖。'),
        ('rice-shrimp', '米虾', '水族', 1, 3, '把水珠抖掉，才看得出有多小。'),
        ('field-snail', '田螺', '水族', 2, 5, '螺盖牢牢关着，里面的住客还在睡。'),
        ('river-clam', '河蚌', '水族', 5, 14, '壳边一圈又一圈，像画歪的等高线。'),
        ('button-clam', '豆蚬', '水族', 1, 3, '两扇小壳夹着细细一层泥。'),
        ('pond-crab', '溪蟹', '水族', 2, 7, '一只钳举得高，一只藏在身后。'),
        ('duckweed', '浮萍小舟', '水族', 2, 5, '一簇小圆叶，刚好托住一滴水。'),
        ('water-chestnut', '双角菱', '水族', 3, 6, '从水里提起来，像一张小弓。'),
        ('hornwort', '金鱼藻', '水族', 7, 24, '细细的叶子替鱼线梳了个头。'),
        ('pebble', '条纹卵石', '拾遗', 2, 7, '中间那道白纹首尾刚好接上。'),
        ('cork', '旧瓶塞', '拾遗', 2, 5, '在水上漂了很久，却还没找到瓶子。'),
        ('button', '蓝纽扣', '拾遗', 1, 3, '四个扣眼里各塞着一颗细沙。'),
        ('tin-spoon', '弯柄锡勺', '拾遗', 9, 17, '凹面倒映出一个颠倒的小池塘。'),
        ('old-boot', '旧雨靴', '拾遗', 15, 31, '沉甸甸的一靴水，害人以为中了大鱼。'),
        ('bamboo-ring', '竹编杯垫', '拾遗', 7, 12, '一圈竹篾散开，露出师傅收尾的活结。'),
        ('bobber', '褪色木浮漂', '拾遗', 4, 12, '漂尖那段红漆依然认得出来。'),
        ('driftwood', '鹿角浮木', '拾遗', 8, 33, '搁在岸边，影子像一头小鹿。'),
        ('bottle-cap', '汽水瓶盖', '拾遗', 2, 4, '边上二十来个小齿，摸起来还有些扎。'),
        ('marble', '猫眼弹珠', '拾遗', 1, 3, '转一转，里面的蓝弧也跟着转。'),
        ('tile', '青瓦片', '拾遗', 4, 13, '弧形的瓦背正好停住一只蜻蜓。'),
    ),
    'uncommon': (
        ('perch', '花鲈', '游鱼', 18, 53, '银色外衣上缀着几排墨点。'),
        ('mandarin', '桂花鳜', '游鱼', 13, 42, '花斑投进倒影，水面像洒了桂花。'),
        ('rainbow-trout', '虹鳟', '游鱼', 20, 55, '腰侧那道彩纹要侧着光才最清楚。'),
        ('snakehead', '乌鳢', '游鱼', 19, 58, '换气时露出的脑袋比浮漂还安静。'),
        ('sunfish', '蓝鳃太阳鱼', '游鱼', 6, 19, '鳃盖后面藏着一枚墨蓝的小印。'),
        ('yellow-perch', '黄鲈', '游鱼', 12, 30, '黑色竖纹像岸边木桩投下的影子。'),
        ('redfin', '红鳍鲴', '游鱼', 11, 32, '岸上的红花映不过它的鳍尖。'),
        ('butterfly-loach', '琵琶鳅', '游鱼', 4, 9, '两片胸鳍平平展开，紧贴石面。'),
        ('chub', '溪流马口', '游鱼', 9, 21, '顺着急流拐弯的速度很快。'),
        ('glass-catfish', '玻璃猫鱼', '游鱼', 5, 10, '背后的水草隔着肚皮也看得见。'),
        ('pearl-gourami', '珍珠丝足', '游鱼', 6, 12, '两根细长的触须垂成丝线。'),
        ('red-sword', '红剑尾', '游鱼', 5, 12, '下半截尾鳍拖出一把小剑。'),
        ('clown-loach', '三带花鳅', '游鱼', 7, 25, '橙色身子被三道粗黑带分成几段。'),
        ('golden-tench', '金丁鱥', '游鱼', 14, 38, '游过阴影，鱼背仍有金光。'),
        ('paddle-crab', '梭子蟹', '水族', 7, 19, '末端的一对扁足像两支小桨。'),
        ('mitten-crab', '毛脚河蟹', '水族', 5, 12, '钳子上绒乎乎，仿佛戴了手套。'),
        ('crayfish', '赤壳螯虾', '水族', 6, 16, '红钳先探上岸，身体慢了半拍。'),
        ('fan-shrimp', '扇手虾', '水族', 4, 9, '两把小扇朝水流张开。'),
        ('ramshorn', '盘蜷螺', '水族', 1, 3, '螺壳盘得又扁又整齐。'),
        ('water-lily', '睡莲花苞', '水族', 5, 12, '花瓣还没张开，先托起了一滴晨露。'),
        ('lotus-pod', '小莲蓬', '水族', 5, 13, '圆孔里还躲着两粒莲子。'),
        ('pocket-watch', '停摆怀表', '拾遗', 4, 7, '两根指针一直指着四点十七分。'),
        ('brass-key', '黄铜钥匙', '拾遗', 3, 9, '齿面磨得发亮，想必曾常常开门。'),
        ('ceramic-whistle', '陶鸟哨', '拾遗', 3, 8, '鸟嘴里还有一小团湿泥。'),
        ('glass-inkwell', '方玻璃墨水瓶', '拾遗', 4, 9, '瓶底留着一圈蓝黑的墨迹。'),
        ('spinning-top', '木陀螺', '拾遗', 3, 8, '在平石上轻轻一捻，竟还能转。'),
        ('embroidered-pouch', '荷叶香囊', '拾遗', 6, 11, '针脚细密，绣成了叶脉。'),
        ('toy-sailboat', '软木帆船', '拾遗', 7, 16, '纸帆早已不见，细桅杆还挺着。'),
        ('mahjong-tile', '白板牌', '拾遗', 2, 5, '从泥里捞起来，擦一擦果然什么都没有。'),
        ('green-glass', '海磨绿玻璃', '拾遗', 2, 6, '水把每条尖边都仔细磨圆了。'),
    ),
    'rare': (
        ('koi', '丹顶锦鲤', '游鱼', 24, 67, '头顶一抹红，像谁蘸朱砂按的指印。'),
        ('gar', '长吻雀鳝', '游鱼', 33, 95, '细长的吻从水面划出一道线。'),
        ('knifefish', '黑羽刀鱼', '游鱼', 17, 38, '肚皮下的长鳍像旗边一样起伏。'),
        ('discus', '七彩盘丽鱼', '游鱼', 8, 17, '侧过身才发现，它薄得像张小圆盘。'),
        ('arowana', '银龙鱼', '游鱼', 35, 88, '大鳞一片搭一片，像屋顶新铺的银瓦。'),
        ('moor', '墨龙睛', '游鱼', 5, 16, '两只鼓眼看向不同的岸。'),
        ('sailfin', '帆鳍塘鳢', '游鱼', 7, 18, '背鳍竖起时，仿佛一张小小的帆。'),
        ('angel', '云纹神仙鱼', '游鱼', 7, 19, '细长的鳍在水里留下两道笔直的影子。'),
        ('puffer', '斑点河豚', '游鱼', 8, 26, '它鼓了鼓腮，变得像颗圆栗子。'),
        ('ghost-eel', '白化鳗', '游鱼', 25, 76, '在暗水里，白色的身子像一个逗号。'),
        ('seahorse', '枝尾海马', '游鱼', 4, 13, '尾巴牢牢卷在一小截草茎上。'),
        ('moon-jelly', '月耳水母', '水族', 8, 28, '透明小伞上印着四弯浅月牙。'),
        ('blue-lobster', '钴蓝螯虾', '水族', 7, 20, '蓝壳在阳光下亮得像搪瓷。'),
        ('hermit', '寄居蟹', '水族', 2, 7, '先钻出来的是蟹，最后才是它的家。'),
        ('cowrie', '虎斑宝螺', '水族', 4, 11, '斑点下面透出一层温润的光。'),
        ('feather-star', '羽枝海百合', '水族', 7, 22, '它抬起细细的羽腕，轻轻梳过水面。'),
        ('scarlet-anemone', '绯红海葵', '水族', 4, 15, '像一朵不肯离开石头的小烟花。'),
        ('message-bottle', '漂流信瓶', '拾遗', 12, 24, '瓶中仅有一行字：在老桥下等你。'),
        ('compass', '渡口罗盘', '拾遗', 5, 11, '晃几下，针尖仍会慢慢回到北边。'),
        ('music-box', '船形八音盒', '拾遗', 8, 18, '转动小锚似的发条，传出两个音符。'),
        ('porcelain-cup', '裂纹青瓷盏', '拾遗', 5, 12, '釉面像结着一层薄薄的春冰。'),
        ('wax-seal', '渡鸦火漆印', '拾遗', 4, 9, '底面反刻的小鸟正衔着一根枝条。'),
        ('lantern', '小舷灯', '拾遗', 12, 26, '红玻璃里还躺着半截旧烛芯。'),
        ('amber-leaf', '叶脉琥珀', '拾遗', 2, 6, '叶片早已褪色，细脉却根根清楚。'),
        ('ammonite', '菊石化石', '拾遗', 5, 18, '在螺旋的尽头，有一颗没抖掉的沙。'),
        ('silver-hairpin', '银杏发簪', '拾遗', 9, 18, '簪头的小银叶上还沾着水珠。'),
    ),
    'epic': (
        ('lantern-koi', '提灯鲤', '游鱼', 22, 57, '夜色里，两根长须各挑起一盏暖灯。'),
        ('paper-kite-ray', '纸鸢鳐', '游鱼', 30, 74, '它拖着一条长尾，仿佛风筝忘了回天上。'),
        ('reed-flute-eel', '芦笛鳗', '游鱼', 34, 81, '水从背鳍间过去，响了声低低的笛音。'),
        ('frost-fin', '霜花鳟', '游鱼', 19, 47, '它呼出的气泡挨在一起，结成六角星。'),
        ('mirror-fish', '双面镜鲳', '游鱼', 12, 34, '左边照见今天，右边的倒影慢了一秒。'),
        ('ink-carp', '洇墨鲫', '游鱼', 13, 36, '游过的水面渐渐洇出一幅远山。'),
        ('sunset-ribbon', '晚霞绶带鱼', '游鱼', 44, 96, '尾巴上的晚霞一直没有褪色。'),
        ('umbrella-jelly', '花伞水母', '水族', 11, 29, '收拢的伞边藏着一圈小小的流苏。'),
        ('clockwork-shrimp', '发条虾', '水族', 6, 15, '尾巴一弹，肚皮里就响起细碎的咔嗒声。'),
        ('potter-crab', '陶匠蟹', '水族', 5, 13, '它把岸泥捏成了比自己还小的杯子。'),
        ('stargazer-snail', '观星螺', '水族', 3, 10, '贴近壳口，仿佛能看见最远处的星。'),
        ('windbell-weed', '风铃水草', '水族', 12, 28, '离水的一刻，叶尖碰出清脆的一声。'),
        ('north-window', '北窗玻璃画', '拾遗', 9, 21, '对着光看，画里小屋的窗户会亮。'),
        ('tide-clock', '潮汐座钟', '拾遗', 12, 30, '表盘只有两格，写着涨潮和退潮。'),
        ('old-star-map', '船长星图', '拾遗', 14, 33, '最亮的星旁边，用铅笔写着一个家字。'),
        ('moon-coin', '缺角月钱', '拾遗', 2, 5, '缺口朝着天空，恰好补上今晚的月亮。'),
        ('rain-chime', '收雨铜铃', '拾遗', 6, 14, '晃一晃，就能听见一场很远的雨。'),
        ('seal-stone', '睡龙砚台', '拾遗', 8, 19, '砚边的小龙蜷着，积水正好没过爪尖。'),
    ),
    'legendary': (
        ('star-sturgeon', '星河鲟', '游鱼', 65, 138, '背甲上的光点连起来，刚好是今夜的星图。'),
        ('gilded-koi', '流金锦鲤', '游鱼', 45, 92, '鳞片掠过水面的瞬间，整个池塘都亮了一下。'),
        ('cloud-whale', '口袋云鲸', '游鱼', 12, 26, '它打了个喷嚏，鼻尖冒出一朵小小的云。'),
        ('midnight-dragon', '子夜墨龙', '游鱼', 78, 156, '夜里看不清它，只看见星星被尾巴依次遮住。'),
        ('solar-jelly', '日冕水母', '水族', 18, 46, '一圈金色触丝浮动，像落水的太阳。'),
        ('island-crab', '背岛巨蟹', '水族', 36, 91, '壳上生着一座小岛，连岸线都看得清。'),
        ('dawn-lotus', '初晓并蒂莲', '水族', 18, 38, '一朵含着月色，一朵刚接住朝霞。'),
        ('lighthouse-seed', '灯塔之芯', '拾遗', 4, 10, '深处那点微光，曾给迷路的小船指过方向。'),
        ('wind-bottle', '季风玻璃瓶', '拾遗', 13, 26, '瓶塞刚一松动，岸边的芦苇就向东倒下。'),
        ('sky-anchor', '云海船锚', '拾遗', 25, 59, '看着笨重，拎起来却比浮漂还轻。'),
    ),
}
_POOLS: dict[str, tuple[dict, ...]] = {
    quality: tuple(
        {'id': key, 'name': name, 'quality': quality, 'category': category,
         'minSize': low, 'maxSize': high, 'note': note}
        for key, name, category, low, high, note in rows
    )
    for quality, rows in _PAGES.items()
}
CATALOG: tuple[dict, ...] = tuple(item for pool in _POOLS.values() for item in pool)
ITEMS: dict[str, dict] = {item['id']: item for item in CATALOG}
_INVALID = '鱼塘存档无法识别，已保留原有进度。'


def _size(key: str, value: object) -> bool:
    entry = ITEMS[key]
    return type(value) in (int, float) and entry['minSize'] <= value <= entry['maxSize']


def validate_state(state: dict) -> None:
    """Reject invalid or newer layouts before interpreting or overwriting a saved round."""
    if not isinstance(state, dict) or state.keys() != {'biteAt', 'records', 'lastCatch'}:
        raise ValueError(_INVALID)
    deadline = state['biteAt']
    if deadline is not None and (type(deadline) is not int or not 0 <= deadline <= 2**53 - 1):
        raise ValueError(_INVALID)
    records = state['records']
    if not isinstance(records, dict) or len(records) > len(ITEMS):
        raise ValueError(_INVALID)
    for key, value in records.items():
        if (key not in ITEMS or not isinstance(value, dict) or value.keys() != {'count', 'best'}
                or type(value['count']) is not int or value['count'] < 1 or not _size(key, value['best'])):
            raise ValueError(_INVALID)
    last = state['lastCatch']
    if last is None:
        return
    if (not isinstance(last, dict) or last.keys() != {'id', 'size'}
            or not isinstance(last['id'], str) or last['id'] not in records
            or not _size(last['id'], last['size']) or last['size'] > records[last['id']]['best']):
        raise ValueError(_INVALID)


def phase(state: dict, now_ms: int) -> str:
    """An absolute millisecond deadline survives hiding the pond and restarting the app."""
    validate_state(state)
    deadline = state['biteAt']
    if deadline is None:
        return 'idle'
    return 'ready' if now_ms >= deadline else 'waiting'


def draw_catch(random: Callable[[], float] = _random) -> dict:
    """Draw a weighted quality, a uniform item within it, then a size as in the web game."""
    roll = random() * 100
    for quality in QUALITIES:
        roll -= quality['weight']
        if roll < 0:
            pool = _POOLS[quality['id']]
            item = pool[int(random() * len(pool))]
            size = item['minSize'] + random() * (item['maxSize'] - item['minSize'])
            # JS Math.round rounds a positive half up, unlike Python's round.
            return {'id': item['id'], 'size': floor(size * 10 + .5) / 10}
    raise ValueError('抽取品质失败。')


def advance(state: dict, now_ms: int, random: Callable[[], float] = _random) -> dict:
    """Propose one cast or reel. The UI only commits it via fishing_save(revision, state)."""
    current = phase(state, now_ms)
    if current == 'waiting':
        raise ValueError('鱼还没咬钩。')
    # Validated records contain only numeric fields. Keep each revision independent.
    updated = {**state, 'records': {key: record.copy() for key, record in state['records'].items()},
               'lastCatch': state['lastCatch'] and state['lastCatch'].copy()}
    if current == 'idle':
        updated['biteAt'] = now_ms + 15_000 + int(random() * 20_001)
    else:
        caught = draw_catch(random)
        updated['biteAt'] = None
        updated['lastCatch'] = caught
        record = updated['records'].setdefault(caught['id'], {'count': 0, 'best': 0})
        record['count'] += 1
        record['best'] = max(record['best'], caught['size'])
    validate_state(updated)
    return updated
