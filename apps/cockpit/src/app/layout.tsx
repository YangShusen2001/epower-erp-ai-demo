import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "离散制造 ERP AI 转化驾驶舱",
  description: "非结构化单据转化草案、工程知识库 RAG 检索与人工确认落库驾驶舱",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="zh-CN">
      <body>{children}</body>
    </html>
  );
}
