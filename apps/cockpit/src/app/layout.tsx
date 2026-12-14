import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "ERP 智能录单助手",
  description: "粘贴文本或上传表格，AI 自动整理销售订单、物料清单与采购报价草稿，人工核对确认后写入 ERP",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="zh-CN">
      <body>{children}</body>
    </html>
  );
}
