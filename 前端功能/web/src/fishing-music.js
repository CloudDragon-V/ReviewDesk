const PREFERENCE_KEY = 'reviewdesk.fishing.music.v1'

/** One lazy audio player; callers invoke open/retry directly inside a user gesture. */
export function createFishingMusic({
  source = new URL('./assets/fishing/creek-reverie.wav', import.meta.url).href,
  createAudio = () => new globalThis.Audio(),
  page = globalThis.document,
  storage = () => globalThis.localStorage,
  onChange = () => {},
} = {}) {
  const state = { muted: false, volume: .25, playing: false, blocked: false }
  const store = () => typeof storage === 'function' ? storage() : storage
  try {
    const saved = JSON.parse(store()?.getItem(PREFERENCE_KEY) || 'null')
    if (typeof saved?.muted === 'boolean') state.muted = saved.muted
    if (typeof saved?.volume === 'number' && Number.isFinite(saved.volume) && saved.volume >= 0 && saved.volume <= 1) state.volume = saved.volume
  } catch { /* A restricted storage area must not prevent opening the pond. */ }

  let audio = null, opened = false, disposed = false, sequence = 0, pending = null
  const snapshot = () => ({ ...state })
  const publish = () => { if (!disposed) onChange(snapshot()) }
  const wanted = () => opened && !disposed && !page?.hidden && !state.muted && state.volume > 0
  function remember() {
    try { store()?.setItem(PREFERENCE_KEY, JSON.stringify({ muted: state.muted, volume: state.volume })) } catch { /* Preference only. */ }
  }
  function pause() {
    sequence++
    pending = null
    audio?.pause()
    state.playing = false
    publish()
  }
  function onPlaying() {
    if (!wanted()) return pause()
    state.playing = true
    state.blocked = false
    publish()
  }
  function onPause() { state.playing = false; publish() }
  function onError() {
    pause()
    state.blocked = wanted()
    publish()
  }
  function player() {
    if (!audio) {
      audio = createAudio()
      audio.preload = 'none'
      audio.loop = true
      audio.volume = state.volume
      audio.muted = state.muted
      audio.addEventListener('playing', onPlaying)
      audio.addEventListener('pause', onPause)
      audio.addEventListener('error', onError)
      audio.src = source
    }
    return audio
  }
  function reconcile() {
    if (audio) { audio.volume = state.volume; audio.muted = state.muted }
    if (!wanted()) { state.blocked = false; pause(); return }
    if (pending !== null || (audio && !audio.paused)) return
    const ticket = ++sequence
    pending = ticket
    state.blocked = false
    publish()
    let media, result
    try {
      media = player()
      // Do not defer this call: the opening click supplies browser playback permission.
      result = media.play()
    } catch {
      pending = null
      state.blocked = wanted()
      publish()
      return
    }
    Promise.resolve(result).then(() => {
      // A previous request can settle after close, hide, mute, or component removal.
      if (!wanted()) { media.pause(); return }
      if (ticket !== sequence) return
      pending = null
      state.playing = !media.paused
      state.blocked = false
      publish()
    }, () => {
      if (ticket !== sequence || disposed) return
      pending = null
      state.playing = false
      state.blocked = wanted()
      publish()
    })
  }
  const visibilityChanged = () => reconcile()
  page?.addEventListener('visibilitychange', visibilityChanged)
  return {
    snapshot,
    open() { if (!disposed) { opened = true; reconcile() } },
    close() { opened = false; state.blocked = false; pause() },
    setMuted(muted) {
      if (disposed || typeof muted !== 'boolean') return
      state.muted = muted; remember(); reconcile(); publish()
    },
    setVolume(volume) {
      if (disposed || typeof volume !== 'number' || !Number.isFinite(volume)) return
      state.volume = Math.max(0, Math.min(1, volume)); remember(); reconcile(); publish()
    },
    retry() {
      if (!wanted()) return
      if (audio?.error) {
        pause()
        try { audio.load() } catch { state.blocked = true; publish(); return }
      }
      reconcile()
    },
    dispose() {
      if (disposed) return
      opened = false
      disposed = true
      sequence++
      pending = null
      page?.removeEventListener('visibilitychange', visibilityChanged)
      if (audio) {
        audio.removeEventListener('playing', onPlaying)
        audio.removeEventListener('pause', onPause)
        audio.removeEventListener('error', onError)
        audio.pause()
        audio.removeAttribute('src')
        audio.load()
      }
      state.playing = false
    },
  }
}
