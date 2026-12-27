"use client";

import { SignedIn } from "@/components/session-gate";
import { Workspaces } from "@/components/workspaces";

export default function HomePage() {
  return <SignedIn>{(user) => <Workspaces user={user} />}</SignedIn>;
}
