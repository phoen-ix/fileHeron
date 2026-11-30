/**
 * Tiny User-Agent heuristic - render "Chrome · Windows" instead of a full
 * UA string. Shared by the account session list and the admin session table.
 */
export function uaShort(ua: string | null, fallback = ''): string {
  if (!ua) return fallback;
  const br = ua.includes('Edg/')
    ? 'Edge'
    : ua.includes('Chrome/')
      ? 'Chrome'
      : ua.includes('Safari/') && !ua.includes('Chrome/')
        ? 'Safari'
        : ua.includes('Firefox/')
          ? 'Firefox'
          : ua.includes('curl/')
            ? 'curl'
            : /python|httpx/i.test(ua)
              ? 'Python'
              : 'Browser';
  // Mobile first: Android user agents carry "Linux; Android" and iOS ones
  // "like Mac OS X", so testing Linux/macOS first labelled every phone session
  // "Linux" or "macOS" - in the very lists people read to decide what to revoke.
  const os = ua.includes('Windows')
    ? 'Windows'
    : ua.includes('Android')
      ? 'Android'
      : /iPhone|iPad|iPod/.test(ua)
        ? 'iOS'
        : /Mac OS X|Macintosh/.test(ua)
          ? 'macOS'
          : ua.includes('Linux')
            ? 'Linux'
            : '';
  return os ? `${br} · ${os}` : br;
}
