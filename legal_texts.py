"""The original wording of the Privacy Policy, Terms of Service and Refund Policy, used until the admin changes it.

Plain text: an empty line starts a new paragraph, "- " a list point, **bold**, *italic*, {words} are filled in by
site_content.py."""

PRIVACY_SUBTITLE = 'Last updated: 28 December 2026 · Compliant with the Privacy Act 1988 (Cth) and Australian Privacy Principles (APPs)'

PRIVACY_SECTIONS = [
    ('1. Commitment to Privacy',
     '{company} (ACN {acn}) ("JOBFLEX", "we", "our", "us") is dedicated to safeguarding the personal '
     'information of our users, employers, and job seekers. We are bound by the *Privacy Act 1988 '
     '(Cth)* and the Australian Privacy Principles (APPs), which regulate how we collect, store, '
     'use, and disclose personal and sensitive information.'),
    ('2. Information We Collect',
     'We collect information strictly necessary to provide talent matching, application tracking, '
     'and employment marketplace services:\n\n'
     '- **Job Seekers:** Full name, email address, contact telephone, geographical location, work '
     'rights status, career headline, resumes/CVs (including parsed work history, education '
     'credentials, and technical competencies), and profile preferences.\n'
     '- **Employers:** Organization name, registered entity name, business registration number (e.g. '
     'ABN, EIN, GSTIN), company address, contact person details, billing records, and posted job '
     'descriptions.\n'
     '- **Technical Information:** IP addresses, browser user-agent, session identifiers, and '
     'aggregated analytical telemetry to ensure security and prevent platform abuse.'),
    ('3. Purpose and Use of Information',
     'Your information is processed for the following operational purposes:\n\n'
     '- Facilitating job applications between candidates and hiring organizations.\n'
     '- Delivering AI-assisted resume writing, resume reviews and interview preparation roadmaps.\n'
     '- Checking that employers and their job ads are genuine.\n'
     '- Taking payments for job ads, issuing invoices and handling refunds.\n'
     '- Communicating critical service updates, application status transitions, and authentication '
     'notices.\n'
     '- Preventing fraudulent listings, unauthorized platform access, and security breaches.\n\n'
     '**We do not sell, rent, or trade your personal information to third-party data brokers or '
     'advertisers.**'),
    ('4. Disclosure to Employers',
     'When a job seeker submits an application or enables their profile for employer discovery, '
     'authorized hiring representatives of the target company receive access to the submitted '
     'resume, cover note, and relevant profile attributes. Employers are bound by applicable '
     'employment privacy standards and must not use candidate details for purposes outside candidate '
     'evaluation.'),
    ('5. Payments and Our Service Providers',
     'Card payments are taken by **Stripe**. Card details are entered on Stripe\'s own page and never '
     'reach JOBFLEX. We send Stripe your email address and what you are buying, and Stripe tells us '
     'whether the payment succeeded, was refunded or is disputed. Stripe handles payment information '
     'under its own privacy policy.\n\n'
     'We also use providers for website hosting, our database and sign-in, sending emails, and AI '
     'tools. They process information for us only to provide these services. The text you send to our '
     'AI resume, interview and chat tools is processed by our AI provider, so please leave out '
     'anything you do not want to share.\n\n'
     'Some of these providers may store or process information outside Australia, including in the '
     'United States.'),
    ('6. Data Security & Storage',
     'All data in transit is encrypted using Transport Layer Security (TLS 1.3). Data at rest is '
     'safeguarded using AES-256 encryption within enterprise-grade PostgreSQL/Supabase '
     'infrastructure. Authentication sessions are secured with cryptographically signed tokens and '
     'HTTP-only, secure cookies. While no internet transmission is 100% infallible, we employ '
     'multi-tier defense controls to prevent unauthorized access or disclosure.'),
    ('7. Access, Correction and Deletion (APP 12 & 13)',
     'Under the APPs, you have the right to request access to the personal data we hold about you '
     'and to request corrections if you believe it is inaccurate or incomplete. You may update your '
     'profile, download your data or delete your account at any time via your user portal or by '
     'contacting our Privacy Officer.\n\n'
     'When an account is deleted, we keep the payment records without the account, because tax and '
     'company law requires a business to keep its financial records.'),
    ('8. Cookies',
     'We use cookies that are needed to keep you signed in, protect forms and remember your choices. '
     'If you block them, you cannot sign in.'),
    ('9. Privacy Officer and Complaints',
     'For inquiries, access requests, or complaints regarding our privacy compliance, please direct '
     'correspondence to:\n\n'
     '**JOBFLEX Privacy Officer**\n\n'
     'Email: {support_email}\n\n'
     'If you are not satisfied with our answer, you can complain to the Office of the Australian '
     'Information Commissioner (OAIC) at oaic.gov.au.'),
]

TERMS_SUBTITLE = 'Effective: 28 December 2026 · Governing law: Victoria, Australia'

TERMS_SECTIONS = [
    ('1. Acceptance of Terms',
     'By registering, browsing, posting, or applying through JOBFLEX ("the Platform"), you agree to '
     'be bound by these Terms of Service, our Privacy Policy and our Refund Policy. If you do not agree to these terms, '
     'you must refrain from using the Platform.'),
    ('2. Employer Obligations & Fair Work Compliance',
     'Employers posting vacancies on JOBFLEX warrant and agree that:\n\n'
     '- All job postings represent genuine, currently open employment or contracting opportunities.\n'
     '- Remuneration and employment conditions comply strictly with the *Fair Work Act 2009 (Cth)*, '
     'relevant Modern Awards, National Minimum Wage standards, and superannuation guarantee '
     'mandates.\n'
     '- Postings do not violate the *Sex Discrimination Act 1984*, *Racial Discrimination Act 1975*, '
     '*Disability Discrimination Act 1992*, or *Age Discrimination Act 2004*.\n'
     '- The company holds a valid, active business registration in its country (e.g. ABN, EIN, '
     'GSTIN, Company No.).\n\n'
     'JOBFLEX reserves the right to immediately suspend or remove any job ad or employer account '
     'that violates these terms or applicable fair employment laws. Our Refund Policy says when money '
     'is returned.'),
    ('3. Job Seeker Accounts & Representations',
     'Job seekers warrant that all credentials, employment histories, and certifications submitted '
     'in profiles, resumes, and applications are accurate and truthful. Any deceptive '
     'representations may result in immediate account termination.'),
    ('4. Prices, Payments & Refunds',
     '- Each job post is charged a flat fee per job (A${job_price} AUD), every time a job is posted. '
     'Bulk uploads are charged per job.\n'
     '- Prices are in Australian dollars. The total shown before you pay is the full price, including '
     'GST. You get a tax invoice on your Billing page.\n'
     '- Payments are processed by Stripe. Your card details never reach JOBFLEX.\n'
     '- A job post goes live only after the payment is confirmed. It stays live for {job_days}, '
     'unless you choose an earlier closing date or buy more time.\n'
     '- There is no subscription. Nothing renews or is charged again by itself.\n'
     '- A price change never affects a job post you already paid for.\n\n'
     'Cancellations and refunds are explained in our Refund Policy, which is part of these terms.'),
    ('5. Intellectual Property & License',
     'JOBFLEX retains all intellectual property rights in the platform design, software code, '
     'algorithms, and brand assets. Users grant JOBFLEX a limited, non-exclusive license to host and '
     'display submitted job listings, company logos, and candidate profiles for the purpose of '
     'operating the talent platform.'),
    ('6. Limitation of Liability',
     'Nothing in these terms excludes, restricts or changes any right or guarantee you have under the '
     '*Australian Consumer Law* or another law that cannot be excluded.\n\n'
     'Otherwise, to the maximum extent permitted by law, JOBFLEX does '
     'not guarantee that candidate applications will result in employment or that posted roles will '
     'be filled. JOBFLEX shall not be liable for indirect, incidental, or consequential damages '
     'resulting from platform use.'),
    ('7. Governing Law & Jurisdiction',
     'These terms are governed by the laws of the State of Victoria, Australia. Any disputes '
     'arising out of these terms shall be subject to the exclusive jurisdiction of the courts of '
     'Victoria.'),
    ('8. Changes and Contact',
     'We may update these terms. The date at the top shows the current version. A change does not '
     'reduce your rights for a job post you already paid for.\n\n'
     'Questions? Write to {company} (ACN {acn}) at {support_email}.'),
]

REFUNDS_SUBTITLE = 'Effective: 28 December 2026 · For employers who pay for job posts'

REFUNDS_SECTIONS = [
    ('1. What You Pay For',
     'Employers pay once for each job post (A${job_price} AUD for {job_days}). There is no '
     'subscription, so there is nothing to cancel later. JOBFLEX is free for job seekers.'),
    ('2. Your Rights Under Australian Law',
     'Our services come with guarantees that cannot be excluded under the *Australian Consumer Law*. '
     'If there is a major failure with the service, you can cancel it and get a refund for the '
     'unused part, or compensation for its reduced value. If a failure is not major, you are '
     'entitled to have it fixed within a reasonable time and, if that is not done, to cancel and get a '
     'refund for the unused part.\n\n'
     '**Nothing in this policy limits these rights.**'),
    ('3. When We Refund You',
     'You can cancel a job post for any reason and get a full refund if you ask us within **48 hours** '
     'of paying. We then take the job post offline.\n\n'
     'We also refund the payment at any time when:\n\n'
     '- you were charged twice for the same job post;\n'
     '- you paid, but your job post did not go live and we cannot publish it promptly;\n'
     '- you were charged a different amount from the total shown before you paid (we refund the '
     'difference);\n'
     '- we removed your job post by mistake and cannot put it back promptly.'),
    ('4. When We Do Not Refund',
     'Unless the law requires it, we do not refund a job post after the 48 hours because:\n\n'
     '- you changed your mind, filled the role or closed the job early;\n'
     '- you received fewer applications than you hoped for.\n\n'
     'We do not refund a job post that we removed because it breaks our Terms of Service, unless the '
     'law requires it.'),
    ('5. Cancelling Before You Pay',
     'A job in your cart costs nothing. You can edit or remove it at any time. If you leave the Stripe '
     'payment page without paying, you are not charged and your job stays in the cart.'),
    ('6. How to Ask for a Refund',
     'Email {support_email} with:\n\n'
     '- the email address of your JOBFLEX account;\n'
     '- the invoice number (it starts with JF- and is on your Billing page) or the job title;\n'
     '- what went wrong.\n\n'
     'Never send us your card details. We aim to answer within 5 business days.'),
    ('7. How the Money Comes Back',
     'Refunds go back through Stripe to the payment method you used. After we approve a refund, it '
     'usually takes 5 to 10 business days to appear, depending on your bank. The refund is also shown '
     'on your Billing page.'),
    ('8. Payments You Do Not Recognise',
     'Please write to us first, so that we can check it quickly. This does not affect your right to '
     'contact your bank.'),
    ('9. Contact',
     '{company} (ACN {acn})\n\n'
     'Email: {support_email}'),
]
