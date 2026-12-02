import type { Route } from "./+types/device-detail";

export function meta(_: Route.MetaArgs) {
  return [{ title: "家電の詳細 - Remo-Trace" }];
}

export { DeviceDetailPage as default } from "~/pages/DeviceDetailPage";
