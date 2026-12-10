import type { Route } from "./+types/live";

export function meta(_: Route.MetaArgs) {
  return [{ title: "Live - Remo-Trace" }];
}

export { LivePage as default } from "~/pages/LivePage";
