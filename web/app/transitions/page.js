import { redirect } from "next/navigation";

// The tab was renamed New Governors and moved to /governors. The daily email's
// footer (and anything bookmarked) still points here.
export default function TransitionsRedirect() {
  redirect("/governors");
}
