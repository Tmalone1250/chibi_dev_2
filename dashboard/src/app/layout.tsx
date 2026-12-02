import type { Metadata } from "next";
import { DashboardNav } from "@/components/DashboardNav";
import "./globals.css";

export const metadata: Metadata = {
  title: "Chibi Trading Agent",
  description: "Autonomous Solana Memecoin Trading Agent Dashboard & Trading Terminal",
  icons: { icon: "/chibi_agent.png" },
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className="dark">
      <body className="min-h-screen bg-[#060911] text-slate-100 antialiased">
        <DashboardNav />
        {children}
      </body>
    </html>
  );
}
