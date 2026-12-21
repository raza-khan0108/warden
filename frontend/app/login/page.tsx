import { LoginForm } from "../../components/LoginForm";

export default function LoginPage({ searchParams }: { searchParams: { error?: string | string[] } }) {
  const e = searchParams.error;
  return <LoginForm error={Array.isArray(e) ? e[0] : e} />;
}
