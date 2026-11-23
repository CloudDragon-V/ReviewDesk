// 20 × 14 的图章，各层依次是物品色、高光、深色细节，与 CatchSprite 的三层绘法一致。
const bottle = [
  'M8 1h5v2h-1v3h2v1h2v5h-1v1H5v-1H4V7h2V6h3V3H8z',
  'M10 3h1v3h-1zM6 8h2v3H6z',
  'M8 1h5v1H8zM9 8h4v1h-1v2H9zM5 12h10v1H5z',
]
const bell = [
  'M9 1h2v1h2v2h1v4h1v1h2v2H3V9h2V8h1V4h1V2h2zM8 11h4v2H8z',
  'M8 4h2v1H9v3H8zM5 9h9v1H5z',
  'M3 10h14v1H3zM9 12h2v1H9z',
]
const lamp = [
  'M7 1h6v1h1v2h-1v1h2v1h1v6h-1v1H5v-1H4V6h1V5h2V4H6V2h1z',
  'M8 2h4v1H8zM6 6h3v5H6zM11 6h3v5h-3z',
  'M7 4h6v1H7zM9 6h2v5H9zM5 11h10v1H5z',
]

export const relicStamps = {
  'old-boot': [
    'M3 1h8v2h-1v5h2v1h4v1h2v2h-1v1H4v-1H3z',
    'M4 2h5v1H4zM5 4h1v5H5zM12 10h3v1h-3z',
    'M3 1h8v1H3zM4 11h6v1H4zM4 12h13v1H4z',
  ],
  'brass-key': [
    'M1 4h1V3h1V2h4v1h2v2h9v2h-1v3h-2V8h-2v2h-2V7H9v1H7v1H3V8H2V7H1z',
    'M3 3h4v1H3zM9 5h8v1H9z',
    'M3 4h3v3H3zM9 6h9v1H9z',
  ],
  'message-bottle': bottle,
  'wind-bottle': bottle,
  'glass-inkwell': [
    'M7 1h6v2h-1v2h2v1h3v6h-1v1H4v-1H3V6h3V5h2V3H7z',
    'M5 7h2v4H5zM8 3h3v1H8z',
    'M7 1h6v1H7zM8 8h7v3H8zM4 12h12v1H4z',
  ],
  'pocket-watch': [
    'M8 0h4v1h1v2h1v1h2v2h1v4h-1v2h-2v1H6v-1H4v-2H3V6h1V4h2V3h2z',
    'M6 5h2V4h4v1h2v2h1v2h-1v2h-2v1H8v-1H6V9H5V7h1z',
    'M9 1h2v1H9zM9 5h1v3h3v1H9zM5 12h2v1H5z',
  ],
  compass: [
    'M7 1h6v1h2v1h2v2h1v4h-1v2h-2v1h-2v1H7v-1H5v-1H3V9H2V5h1V3h2V2h2z',
    'M7 3h6v1h2v2h1v2h-1v2h-2v1H7v-1H5V8H4V6h1V4h2z',
    'M13 3h1v3h-1v1h-2v1H9v1H7v2H6V8h1V7h2V6h2V5h1V4h1z',
  ],
  button: [
    'M7 1h6v1h2v1h1v1h1v2h1v3h-1v2h-2v1h-2v1H7v-1H5v-1H3V9H2V6h1V4h1V3h1V2h2z',
    'M7 2h6v1H7zM5 3h2v1H5zM4 4h1v3H4z',
    'M6 5h3v2H6zM11 5h3v2h-3zM6 8h3v2H6zM11 8h3v2h-3z',
  ],
  'old-star-map': [
    'M3 1h14v1h1v3h-2v6h1v1h-1v1H3v-1H2V9h2V4H2V2h1z',
    'M5 3h9v1H5zM5 5h9v5H5zM4 11h11v1H4z',
    'M3 2h13v1H3zM6 8h2v1H6zM8 7h2v1H8zM10 6h1v1h-1zM11 5h2v1h-2zM3 10h12v1H3z',
  ],
  'tin-spoon': [
    'M14 1h3v1h1v3h-1v2h-3v1h-3v1H9v1H7v1H5v2H2v-2h1v-1h2V9h2V8h2V7h2V6h1V3h1V2h1z',
    'M14 2h2v1h-2zM13 3h1v2h-1zM4 10h2v1H4z',
    'M15 5h2v1h-2zM12 6h3v1h-3zM2 12h2v1H2z',
  ],
  bobber: [
    'M9 0h2v4h1v1h1v2h1v3h-1v1h-2v3H9v-3H7v-1H6V7h1V5h1V4h1z',
    'M7 7h6v2H7zM8 5h1v1H8z',
    'M9 0h2v1H9zM9 11h2v3H9z',
  ],
  lantern: lamp,
  'lighthouse-seed': lamp,
  'toy-sailboat': [
    'M9 0h2v2h1v1h1v1h1v1h1v1h1v2h-5v1h8v1h-1v1h-2v1h-2v1H5v-1H3v-1H2v-1H1V9h8V8H3V7h1V6h1V5h1V4h1V3h1V2h1z',
    'M8 3h1v5H4V7h1V6h1V5h1V4h1zM3 10h13v1H3z',
    'M9 0h1v9H9zM5 12h9v1H5z',
  ],
  'sky-anchor': [
    'M9 0h2v1h2v3h-1v1h-1v1h4v2h-4v3h1v-1h2V9h1V7h3v4h-2v1h-2v1h-2v1H8v-1H6v-1H4v-1H2V7h3v2h1v1h2v1h1V8H5V6h4V5H8V4H7V1h2z',
    'M9 2h2v1H9zM10 6h4v1h-4zM3 8h1v2H3z',
    'M7 7h3v1H7zM8 12h4v1H8z',
  ],
  'rain-chime': bell,
  'porcelain-cup': [
    'M2 3h13v1h3v1h1v3h-1v1h-4v1h-1v1h-2v1H6v-1H4v-1H3V8H2z',
    'M4 4h8v1H4zM4 6h1v3H4zM15 5h2v2h-2z',
    'M2 3h13v1H2zM6 11h6v1H6z',
  ],
  'mahjong-tile': [
    'M6 1h8v1h1v10h-1v1H5v-1H4V3h1V2h1z',
    'M6 2h7v8H6z',
    'M14 3h1v9h-1zM5 12h9v1H5z',
  ],
}
