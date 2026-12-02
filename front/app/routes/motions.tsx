import type { Route } from "./+types/motions";

export function meta(_: Route.MetaArgs) {
  return [{ title: "モーション - Remo-Trace" }];
}

export { MotionsPage as default } from "~/pages/MotionsPage";
