import { CockpitShell } from "@/components/CockpitShell";

export default function HomePage() {
  const erpnextUrl = process.env.NEXT_PUBLIC_ERPNEXT_URL || "http://localhost:8080";
  return <CockpitShell erpnextUrl={erpnextUrl} />;
}
