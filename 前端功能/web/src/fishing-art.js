export function fishingArt(itemId = 'crucian') {
  return new URL(`./assets/fishing/catalog/${itemId}.png`, import.meta.url).href
}
