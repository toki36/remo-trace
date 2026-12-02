import type { Route } from "./+types/login";

import { LoginPage } from "~/pages/LoginPage";

export function meta(_: Route.MetaArgs) {
  return [{ title: "ログイン - Remo-Trace" }];
}

export default function Login() {
  return <LoginPage />;
}
