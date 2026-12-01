import type { Route } from "./+types/bindings";

export function meta(_: Route.MetaArgs) {
  return [{ title: "紐付け - Remo-Trace" }];
}

export { BindingsPage as default } from "~/pages/BindingsPage";
