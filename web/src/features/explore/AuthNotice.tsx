import { Button } from "@ui";
import { UserRound, X } from "lucide-react";
import { Link } from "react-router-dom";

interface AuthNoticeProps {
  onDismiss?: () => void;
}

export function AuthNotice({ onDismiss }: AuthNoticeProps) {
  return (
    <div className="flex items-start gap-3 rounded-lg border border-warning-700/30 bg-warning-50/10 p-4 text-sm text-warning-700">
      <UserRound size={18} className="mt-0.5 shrink-0 text-warning-700" />
      <div className="min-w-0 flex-1">
        <p className="font-medium">Connect your YouTube Music account</p>
        <p className="text-warning-800">
          Your personalized home feed is hidden until you paste your account credentials. Set it up
          in{" "}
          <Link
            to="/settings/sources"
            className="font-medium underline underline-offset-2 hover:text-warning-900"
          >
            Settings → Sources
          </Link>
          . Charts, moods, and search still work without it.
        </p>
      </div>
      {onDismiss ? (
        <Button
          type="button"
          variant="ghost"
          size="xs"
          aria-label="Dismiss notice"
          onClick={onDismiss}
          icon={<X size={14} />}
          className="shrink-0 text-warning-700 hover:bg-warning-700/10"
        />
      ) : null}
    </div>
  );
}
