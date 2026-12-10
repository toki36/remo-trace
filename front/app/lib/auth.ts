/**
 * ログイン状態まわりの小さなヘルパー。
 * 画面側の 401 誘導と、ログイン後の戻り先を 1 か所で決める。
 */

export const LOGIN_PATH = "/login";

/** API が 401 を返したときのエラー。呼び出し側で文言を変えられる。 */
export class UnauthorizedError extends Error {
  /** HTTP 401。文言に依存せず、呼び出し側が再接続などを止められるようにする。 */
  readonly status = 401;

  constructor(message = "ログインが必要です") {
    super(message);
    this.name = "UnauthorizedError";
  }
}

export function isLoginPath(pathname: string): boolean {
  return pathname === LOGIN_PATH || pathname.startsWith(`${LOGIN_PATH}/`);
}

/** ログイン後の戻り先。外部サイトやログイン画面自身は受け付けない。 */
export function safeNextPath(next: string | null | undefined): string {
  if (!next) return "/";
  if (!next.startsWith("/") || next.startsWith("//")) return "/";
  if (isLoginPath(next)) return "/";
  return next;
}

/** ログイン画面の URL。今のページを next に残す。 */
export function loginUrl(pathname: string, search = ""): string {
  if (isLoginPath(pathname)) return LOGIN_PATH;
  return `${LOGIN_PATH}?next=${encodeURIComponent(`${pathname}${search}`)}`;
}

/** ログイン画面へ移動する。SSR とログイン画面では何もしない。 */
let navigate = (url: string): void => {
  window.location.assign(url);
};

/** テスト用に移動処理を差し替える。 */
export function setLoginNavigator(fn: ((url: string) => void) | undefined): void {
  navigate =
    fn ??
    ((url: string) => {
      window.location.assign(url);
    });
}

export function redirectToLogin(): void {
  if (typeof window === "undefined") return;
  const { pathname, search } = window.location;
  if (isLoginPath(pathname)) return;
  navigate(loginUrl(pathname, search));
}
