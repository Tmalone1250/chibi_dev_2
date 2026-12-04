import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "CHIBI Manual Trading Terminal",
  description: "CHIBI Manual Solana Trading Terminal — Step 1 Application Foundation",
  icons: { icon: "/chibi_agent.png" },
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className="dark">
      <body className="min-h-screen bg-[#060911] text-slate-100 antialiased">
        {children}
      </body>
    </html>
  );
}
