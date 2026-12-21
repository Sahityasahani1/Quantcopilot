"use client";

import { useEffect, useState } from "react";
import { Header } from "./Header";
import { Sidebar } from "./Sidebar";

export function AppShell({ children }: { children: React.ReactNode }) {
  const [isMobileNavOpen, setIsMobileNavOpen] = useState(false);

  useEffect(() => {
    if (!isMobileNavOpen) return;

    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") setIsMobileNavOpen(false);
    };
    window.addEventListener("keydown", closeOnEscape);
    return () => window.removeEventListener("keydown", closeOnEscape);
  }, [isMobileNavOpen]);

  useEffect(() => {
    const desktopQuery = window.matchMedia("(min-width: 768px)");
    const closeOnDesktop = (event: MediaQueryListEvent) => {
      if (event.matches) setIsMobileNavOpen(false);
    };
    desktopQuery.addEventListener("change", closeOnDesktop);
    return () => desktopQuery.removeEventListener("change", closeOnDesktop);
  }, []);

  return (
    <>
      <Header
        isMobileNavOpen={isMobileNavOpen}
        onToggleNavigation={() => setIsMobileNavOpen((isOpen) => !isOpen)}
      />
      <div className="relative flex min-h-0 flex-1 overflow-hidden">
        {isMobileNavOpen && (
          <div
            aria-hidden="true"
            className="fixed inset-x-0 bottom-0 top-[3.25rem] z-40 bg-black/60 backdrop-blur-[2px] md:hidden"
            onClick={() => setIsMobileNavOpen(false)}
          />
        )}
        <Sidebar
          isMobileOpen={isMobileNavOpen}
          onMobileClose={() => setIsMobileNavOpen(false)}
        />
        <main className="min-h-0 min-w-0 flex-1 overflow-auto overscroll-contain bg-[#080A09] p-3 sm:p-4 md:p-6">
          {children}
        </main>
      </div>
    </>
  );
}
