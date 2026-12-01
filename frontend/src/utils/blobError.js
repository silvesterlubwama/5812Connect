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
        const body = JSON.parse(text);
        if (body.offline) return 'No connection to the server — try again once you are back online';
        return body.detail || body.error || fallback;
      } catch {
        // An ingress timeout or gateway error answers with HTML, not JSON.
        const status = e?.response?.status;
        if ([502, 503, 504].includes(status) || /<html/i.test(text)) {
          return 'The server took too long to build that file — try again, or with fewer items';
        }
        return text.slice(0, 200) || fallback;
      }
    } catch {
      return fallback;
    }
  }
  return data?.detail || e?.message || fallback;
}

export default blobErrorMessage;
