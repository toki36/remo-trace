import type { Route } from "./+types/dashboard";
import { DashboardPage } from "../pages/DashboardPage";

export function meta({}: Route.MetaArgs) {
  return [
    { title: "ダッシュボード - Remo-Trace" },
    { name: "description", content: "Gesture Smart Home Management Dashboard" },
  ];
}

export default function Dashboard() {
  return <DashboardPage />;
}
