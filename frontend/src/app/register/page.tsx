import type { Metadata } from "next";
import { Suspense } from "react";
import { AuthForm } from "@/components/auth-form";
import { SignedOut } from "@/components/session-gate";

export const metadata: Metadata = { title: "Create account · Threadline" };

export default function RegisterPage() {
  return (
    <Suspense>
      <SignedOut>
        <AuthForm mode="register" />
      </SignedOut>
    </Suspense>
  );
}
