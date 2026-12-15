// Mirrors aegis/api/passwords.py; the API enforces the same rules.
export type PasswordRule = { id: string; label: string; passes: (password: string, email: string) => boolean };

export const PASSWORD_RULES: PasswordRule[] = [
  { id: "length", label: "At least 8 characters", passes: (p) => p.length >= 8 && p.length <= 128 },
  { id: "upper", label: "An uppercase letter (A–Z)", passes: (p) => /[A-Z]/.test(p) },
  { id: "lower", label: "A lowercase letter (a–z)", passes: (p) => /[a-z]/.test(p) },
  { id: "number", label: "A number (0–9)", passes: (p) => /[0-9]/.test(p) },
  { id: "symbol", label: "A symbol, like ! @ # $ %", passes: (p) => /[^A-Za-z0-9\s]/.test(p) },
  { id: "spaces", label: "No spaces at the start or end", passes: (p) => p === p.trim() },
  {
    id: "email",
    label: "Doesn't contain your email name",
    passes: (p, email) => {
      const local = email.split("@")[0]?.toLowerCase() ?? "";
      return local.length < 3 || !p.toLowerCase().includes(local);
    }
  }
];

export function passwordIsValid(password: string, email: string) {
  return PASSWORD_RULES.every((rule) => rule.passes(password, email));
}
