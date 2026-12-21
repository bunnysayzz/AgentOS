import { Link } from 'react-router-dom'
import AuthLayout from '@/components/AuthLayout'

const SECTIONS = [
  {
    title: '1. Who We Are',
    body: 'AgentOS Studio is open-source software for building and running agentic AI systems. This policy describes the hosted instance the project operates and, where it differs, a self-hosted install. If you self-host, you are the operator: your data stays on infrastructure you control, and the project receives none of it. The person or organisation running the instance you use is responsible for that instance.',
  },
  {
    title: '2. Data We Collect',
    body: 'Account data: name, email address, username, and a profile picture if your sign-in provider shares one. Content you create: workspaces, agents, workflows, prompts, tools, encrypted secrets, memory entries, artifacts, run and execution logs, telemetry and audit events. Technical data: IP address, browser type and device information, kept for security and reliability. Guest demo use creates no account; demo content is shared sample data, so do not put anything private in it.',
  },
  {
    title: '3. Authentication',
    body: 'Sign-in depends on how the instance is configured. With Firebase Authentication, Google stores a hashed credential and we never receive your password. With local email and password accounts, the server receives your password over the connection only to check it, and stores a bcrypt hash of it, never the password itself; nobody can read your password back from that hash. With Google or SSO sign-in, the provider shares your name, email and profile picture with the instance. Two-factor secrets and API keys are stored hashed or encrypted, and API keys are shown once at creation.',
  },
  {
    title: '4. How We Use Your Data',
    body: 'To run the service: authenticate you, store your content, run agents and workflows, route requests to the AI providers and tools you configure, enforce budgets and approvals, prevent abuse, keep audit logs, and contact you about your account where the instance has a mail route configured. Your content is not sold and is not used to train models by AgentOS itself.',
  },
  {
    title: '5. Third-Party AI Providers',
    body: 'When you configure an AI provider, prompts and content sent to it are transmitted to that provider to generate responses, under that provider\'s own privacy policy and terms. The same applies to connectors, MCP servers, webhooks and tools you connect: data you send through them goes to those services. AgentOS does not choose these for you. Configure only providers you trust with the data you send, and check whether they retain or train on it.',
  },
  {
    title: '6. Storage & Security',
    body: 'Where data lives depends on the install. The hosted instance runs on Heroku, with Google Cloud Firestore and Firebase services for data and authentication where configured. A self-hosted install may instead use SQLite, Postgres, MySQL or MongoDB, local disk or an S3-compatible bucket, and no Firebase at all; the operator chooses. Secrets and provider keys are encrypted at rest with a key the operator controls. Access is authenticated and workspace-scoped, and direct client access to the database is denied. No system is perfectly secure; we cannot guarantee absolute security.',
  },
  {
    title: '7. Data Retention',
    body: 'Account and workspace content is kept while your account is active. Deleted agents, workflows, prompts and tools move to Trash and stay there, with no auto-delete, until you restore them, permanently delete them, or delete the workspace or account. Telemetry and audit rows are pruned after the retention window the operator sets, 90 days by default. When you delete your account, your profile and content are removed, except records the operator must keep by law or for security investigation, such as audit logs inside their retention window. Backups the operator takes follow the operator\'s own backup retention.',
  },
  {
    title: '8. Your Rights (GDPR & CCPA)',
    body: 'Depending on your jurisdiction, you may have the right to access, correct, export and delete your personal data, and to object to or restrict certain processing. Most of this is self-service in Settings: edit your profile, export your data as a file (secrets are redacted in the export, never exported raw), and delete your account. Export and deletion ask you to sign in again first. For anything else, use the contact route in section 12. On a self-hosted instance, these requests go to whoever operates it.',
  },
  {
    title: '9. Cookies & Analytics',
    body: 'The app uses only essential cookies and local storage for authentication, session persistence and your own preferences such as theme. Error reporting (Sentry) and analytics run only if the operator explicitly configures them; they are off by default and are not used to track you across unrelated sites. The update check asks GitHub for the latest release and sends no user data. You can block non-essential storage in your browser, though sign-in may stop working.',
  },
  {
    title: '10. Children',
    body: 'The service is not directed at children under 13, or the applicable minimum age in your jurisdiction. We do not knowingly collect personal data from children. If you believe a child has provided data, contact us through section 12 and it will be deleted.',
  },
  {
    title: '11. Changes to This Policy',
    body: 'This policy may change as the software evolves. Material changes are announced in the service or in the release notes. The date at the top shows the last update. Continued use after a change takes effect means you accept the updated policy.',
  },
  {
    title: '12. Contact & Complaints',
    body: 'There is no support email for this project, and this page will not invent one. For privacy questions about the hosted instance, open a GitHub issue at github.com/bunnysayzz/AgentOS/issues without including private data, or use the private security form at github.com/bunnysayzz/AgentOS/security/advisories/new if the request itself is sensitive. For a self-hosted instance, contact its operator. If you are in the EU or EEA, you also have the right to lodge a complaint with your local data protection authority.',
  },
]

export default function Privacy() {
  return (
    <AuthLayout eyebrow="AgentOS Studio | Legal" title="Privacy Policy" subtitle="Last updated: December 2026">
      <Link to="/" className="inline-block text-sm text-primary-400 hover:text-primary-300 transition-colors">
        ← Back to AgentOS
      </Link>
      <p className="text-surface-400 text-sm leading-relaxed">
        This Privacy Policy explains what information AgentOS Studio collects, how it is used, and the choices you have. By using the Service, you agree to the practices described here.
      </p>
      <div className="space-y-6">
        {SECTIONS.map((s) => (
          <section key={s.title}>
            <h2 className="text-lg font-semibold text-surface-100">{s.title}</h2>
            <p className="text-surface-300/90 leading-relaxed mt-2 text-sm">{s.body}</p>
          </section>
        ))}
      </div>
      <div className="pt-4 border-t border-surface-800/60 text-sm text-surface-500">
        <Link to="/terms" className="text-primary-400 hover:text-primary-300 transition-colors">
          Read the Terms of Service →
        </Link>
      </div>
    </AuthLayout>
  )
}
