"use client";

/**
 * Dedicated Accounts / Finance Staff Portal — `/dashboard/accounts`.
 *
 * Strictly scoped to `accounts` and `admin` roles. Clinic front-desk `staff`,
 * `supervisor`, providers, and patients are redirected away immediately.
 * Backend `/api/finance/*` independently enforces HTTP 403 for all other roles.
 */

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import DashboardShell from "../components/DashboardShell";
import AccountsSettlementsConsole from "../components/AccountsSettlementsConsole";
import { Banner, SkeletonRows } from "@/components/ui";
import {
  Banknote,
  FileCheck,
  IndianRupee,
  RotateCcw,
  Wallet,
} from "@/components/ui/icons";

const TABS = [
  { id: "overview", label: "Overview & Analytics", icon: IndianRupee },
  { id: "qr", label: "UPI QR Verifications", icon: FileCheck },
  { id: "settlements", label: "Wallets & Settlements", icon: Wallet },
  { id: "commissions", label: "Cash Commissions Owed", icon: Banknote },
  { id: "refunds", label: "Manual Refunds", icon: RotateCcw },
];

export default function AccountsDashboardPage() {
  const router = useRouter();
  const [activeTab, setActiveTab] = useState("overview");
  const [authorized, setAuthorized] = useState<boolean | null>(null);

  useEffect(() => {
    try {
      const token = typeof window !== "undefined" ? localStorage.getItem("token") : null;
      const userStr = typeof window !== "undefined" ? localStorage.getItem("user") : null;
      if (!token || !userStr) {
        router.replace("/auth/login?redirect=/dashboard/accounts");
        return;
      }
      const user = JSON.parse(userStr);
      const role = String(user?.role || "").toLowerCase();
      if (role !== "accounts" && role !== "admin") {
        setAuthorized(false);
        return;
      }
      setAuthorized(true);
    } catch {
      router.replace("/auth/login?redirect=/dashboard/accounts");
    }
  }, [router]);

  return (
    <DashboardShell
      role="accounts"
      title="Finance & Settlements"
      subtitle="Platform-wide UPI QR verification, wallet settlements & reconciliation"
      tabs={TABS}
      activeTab={activeTab}
      onTabChange={setActiveTab}
    >
      {authorized === null ? (
        <SkeletonRows rows={4} />
      ) : authorized === false ? (
        <Banner tone="urgent">
          <strong>Access restricted.</strong> This portal is strictly for dedicated Accounts / Finance staff and Platform Admins. Clinic front-desk staff and other roles cannot access platform-wide settlements.
        </Banner>
      ) : (
        <AccountsSettlementsConsole
          externalTab={activeTab}
          hideInternalTabs
          onTabChange={setActiveTab}
        />
      )}
    </DashboardShell>
  );
}
