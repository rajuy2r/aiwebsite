# Microboss HR and Attendance source reference

The standalone HR application is in the Build Channel One HR Portal workspace under work/channel-one-hr-source. This folder contains the legacy Django source for comparing workflows and mapping data into that Next.js and Prisma application.

Start with apps/hr/models.py and its migrations for the legacy data model, apps/cms/urls.py and views.py for workflows, and apps/reports/attendance_pdf.py for PDF generation. The accounts and notifications code shows legacy access and leave notification behavior. The templates preserve the legacy forms and reports.

This is reference source. Integrate features and data through the standalone project's own API and Prisma schema. The bundle contains no database export, employee records, environment files or private keys.
