// Generated 4 × 4 atlases are presentation assets, never identifiers in the save.
const atlases = {
  catch: new URL('./assets/fishing/catch-atlas.png', import.meta.url).href,
  relic: new URL('./assets/fishing/relic-atlas.png', import.meta.url).href,
}
export const catchTiles = Object.freeze({ carp: 0, trout: 1, crucian: 2, crab: 3, shrimp: 4, snail: 5, jelly: 6, waterlily: 7,
  koi: 8, catfish: 9, angelfish: 10, eel: 11, clam: 12, crayfish: 13, lotuspod: 14, bobber: 15 })
export const relicTiles = Object.freeze({ boot: 0, key: 1, bottle: 2, inkwell: 3, watch: 4, compass: 5, button: 6, starmap: 7,
  spoon: 8, lantern: 9, sailboat: 10, anchor: 11, bell: 12, cup: 13, mahjong: 14, satchel: 15 })

const baseShapes = { fish: 'carp', longfish: 'trout', roundfish: 'crucian', crab: 'crab', shrimp: 'shrimp', shell: 'clam', jelly: 'jelly', plant: 'waterlily' }
// Preserve every previously dedicated relic silhouette before falling back to a
// generic keepsake. Both bottle IDs and both lamp IDs intentionally share art.
const relicShapes = {
  'old-boot': 'boot', 'brass-key': 'key', 'message-bottle': 'bottle', 'wind-bottle': 'bottle', 'glass-inkwell': 'inkwell',
  'pocket-watch': 'watch', compass: 'compass', button: 'button', 'old-star-map': 'starmap', 'tin-spoon': 'spoon',
  lantern: 'lantern', 'lighthouse-seed': 'lantern', 'toy-sailboat': 'sailboat', 'sky-anchor': 'anchor',
  'rain-chime': 'bell', 'porcelain-cup': 'cup', 'mahjong-tile': 'mahjong', 'embroidered-pouch': 'satchel',
}
const creatureShapes = {
  'grass-carp': 'carp', 'black-carp': 'carp', 'common-carp': 'carp', 'silver-carp': 'carp',
  koi: 'koi', 'gilded-koi': 'koi', 'lantern-koi': 'koi', 'yellow-catfish': 'catfish', 'glass-catfish': 'catfish',
  angel: 'angelfish', 'ghost-eel': 'eel', 'reed-flute-eel': 'eel', 'pond-loach': 'eel', 'stone-loach': 'eel',
  'midnight-dragon': 'eel', 'field-snail': 'snail', ramshorn: 'snail', 'stargazer-snail': 'snail',
  'river-clam': 'clam', 'button-clam': 'clam', cowrie: 'clam', crayfish: 'crayfish', 'blue-lobster': 'crayfish',
  'lotus-pod': 'lotuspod', 'water-lily': 'waterlily', 'dawn-lotus': 'waterlily',
}

/** Select an atlas cell without changing catalog IDs, probabilities or records. */
export function fishingArt(sprite = 'fish', itemId = '') {
  let atlas = 'catch', shape
  if (itemId === 'bobber') shape = 'bobber'
  else if (Object.hasOwn(relicShapes, itemId)) { atlas = 'relic'; shape = relicShapes[itemId] }
  else if (sprite === 'relic') { atlas = 'relic'; shape = 'satchel' }
  else shape = Object.hasOwn(creatureShapes, itemId) ? creatureShapes[itemId] : Object.hasOwn(baseShapes, sprite) ? baseShapes[sprite] : 'carp'
  const tile = (atlas === 'catch' ? catchTiles : relicTiles)[shape]
  const x = (tile % 4) * 100, y = Math.floor(tile / 4) * 100
  return { atlas, shape, tile, url: atlases[atlas], x, y, viewBox: `${x} ${y} 100 100` }
}

/** Mild color grading retains the generated shading, eyes and material detail. */
export function fishingArtTone(color) {
  if (!/^#[0-9a-f]{6}$/i.test(color || '')) return 'none'
  const rgb = [1, 3, 5].map(start => parseInt(color.slice(start, start + 2), 16) / 255)
  const [red, green, blue] = rgb, max = Math.max(...rgb), min = Math.min(...rgb), span = max - min
  let hue = 0
  if (span) hue = (max === red ? (green - blue) / span + (green < blue ? 6 : 0) : max === green ? (blue - red) / span + 2 : (red - green) / span + 4) * 60
  const rotation = span ? (hue / 360 - .5) * 36 : 0
  const saturation = .92 + (max ? span / max : 0) * .16
  const brightness = .95 + (.2126 * red + .7152 * green + .0722 * blue) * .12
  return `hue-rotate(${rotation.toFixed(2)}deg) saturate(${saturation.toFixed(3)}) brightness(${brightness.toFixed(3)})`
}
