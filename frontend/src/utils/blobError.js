/**
 * A failed blob download hides its reason: axios hands back a Blob, so
 * `e.response.data.detail` is always undefined and every PDF error reads the
 * same. This pulls the real message out.
 */
export async function blobErrorMessage(e, fallback = 'Download failed') {
  const data = e?.response?.data;
  if (data instanceof Blob) {
    try {
      const text = await data.text();
      try {
        return JSON.parse(text).detail || text.slice(0, 300) || fallback;
      } catch {
        return text.slice(0, 300) || fallback;
      }
    } catch {
      return fallback;
    }
  }
  return data?.detail || e?.message || fallback;
}

export default blobErrorMessage;
