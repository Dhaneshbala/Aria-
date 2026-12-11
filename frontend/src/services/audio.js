// MediaRecorder MIME negotiation. Chrome records WebM/Opus; Safari records
// MP4/AAC. Hard-coding `audio/webm` made the mic fail silently on Safari
// (the constructor throws before permission is even useful), so prefer the
// best supported container and fall back to the browser default.
const RECORDER_MIME_CANDIDATES = [
  'audio/webm;codecs=opus',
  'audio/webm',
  'audio/mp4',
  'audio/ogg;codecs=opus',
]

export function pickRecorderMime() {
  if (typeof MediaRecorder === 'undefined') return ''
  if (typeof MediaRecorder.isTypeSupported !== 'function') return ''
  return RECORDER_MIME_CANDIDATES.find(type => MediaRecorder.isTypeSupported(type)) || ''
}

export function createRecorder(stream) {
  const mime = pickRecorderMime()
  if (mime) {
    try {
      return new MediaRecorder(stream, { mimeType: mime })
    } catch {
      // Some browsers report support but reject the exact codec string.
    }
  }
  return new MediaRecorder(stream)
}

export function recorderBlob(chunks, recorder) {
  const type = recorder?.mimeType || pickRecorderMime() || 'audio/webm'
  return new Blob(chunks, { type })
}
