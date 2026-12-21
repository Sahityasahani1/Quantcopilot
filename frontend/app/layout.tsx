import type { Metadata } from "next";
import "./globals.css";
import { AppShell } from "../components/AppShell";
import { AuthGate } from "../components/AuthGate";

export const metadata: Metadata = {
  title: "QuantCopilot AI - Trading & Market Analytics",
  description: "Live Indian market prices, AI price forecasts, portfolio tracking and risk monitoring in one place."
};

export default function RootLayout({
  children
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en" className="dark">
      <body className="flex h-dvh min-h-0 flex-col overflow-hidden bg-[#080A09] font-sans text-[#F2F0E8] antialiased selection:bg-[#0E6B50] selection:text-white">
        <AuthGate>
          <AppShell>{children}</AppShell>
        </AuthGate>
      </body>
    </html>
  );
}
