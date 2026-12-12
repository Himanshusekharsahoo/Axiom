import type { Metadata, Viewport } from "next";
import { IBM_Plex_Sans } from "next/font/google";
import "./globals.css";
import "@/styles/axiom-landing.css";
import "@/styles/axiom-auth.css";
import "@/styles/axiom-design-system.css";
import { AppProviders } from "@/components/providers/AppProviders";
import { Header } from "@/components/layout/Header";

const ibmPlexSans = IBM_Plex_Sans({
  subsets: ["latin"],
  weight: ["400", "500", "600", "700"],
  variable: "--font-axiom-plex-sans",
  display: "swap",
});

export const metadata: Metadata = {
  title: "AXIOM — Research intelligence you can verify",
  description: "A research intelligence workspace for structured investigations, multi-source synthesis and traceable, citation-backed insights.",
  openGraph: {
    title: "AXIOM — Research intelligence you can verify",
    description: "A research intelligence workspace for structured investigations, multi-source synthesis and traceable, citation-backed insights.",
    siteName: "AXIOM",
    type: "website",
  },
  icons: {
    icon: [
      {
        url: "/icon-light-32x32.png",
        media: "(prefers-color-scheme: light)",
      },
      {
        url: "/icon-dark-32x32.png",
        media: "(prefers-color-scheme: dark)",
      },
      {
        url: "/icon.svg",
        type: "image/svg+xml",
      },
    ],
    apple: "/apple-icon.png",
  },
};

export const viewport: Viewport = {
  colorScheme: "dark",
  themeColor: "#07080c",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en" className="dark">
      <body className={`${ibmPlexSans.variable} bg-slate-950 text-slate-100 antialiased selection:bg-blue-600 selection:text-white`}>
        <AppProviders>
          <div className="flex min-h-screen flex-col">
            <Header />
            <main className="flex-1">{children}</main>
          </div>
        </AppProviders>
      </body>
    </html>
  );
}
