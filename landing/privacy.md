# Privacy on the Kenweave website

This website sets no cookies and loads no tracking scripts. The server keeps a short access log. This page says what the log holds, why, and for how long.

## Who is responsible

The Kenweave project runs this website and is the controller of the data on this page. Write to privacy@kenweave.com with each question or request about your data.

## What the server logs

For each request to this website, the web server writes one line to its access log. The line holds:

- Your IP address.
- The date and the time of the request.
- The page or the file that you asked for, and the request method.
- The status code of the answer and the time the answer took.
- The user agent: the name and the version of your browser or program.
- The referrer: the page that linked to this website, if your browser sends it.

The reverse proxy in front of the web server also writes an access log with the same kind of data.

## The contact form

The [contact form](contact.html) collects your name, your e-mail address and your message. We use them to answer your message. The legal basis is the same as for the access log: our legitimate interest, GDPR Art. 6(1)(f). We keep a message for 12 months, and we delete it earlier when you ask. The form works without JavaScript and without cookies. It checks the request with a hidden field and a time check, so a program that fills the form quickly or incorrectly gets no different answer than a person.

## Why

We use the log to run the website, to find errors and to protect the server from attacks. We also use it to count the visits to each page. The legal basis is our legitimate interest in a website that works, is safe and is useful, GDPR Art. 6(1)(f).

To count visitors, a program reads the log and makes a mark for each visitor of the day. The mark is a hash of the day, a secret value, the kind of client and your IP address. The mark stays in memory only. The program never writes it to disk, and it changes each day. The program writes only the counts to its database.

## How long we keep it

- The access log: the server starts a new log file each day and keeps the files of the last 7 days. Then it deletes the oldest file. So an IP address stays in the log for about one week.
- The counts: the database holds counts only, with no IP address and no visitor mark. The counts per page, per referring website and per bot stay for 12 months. The daily totals stay longer, because they hold no personal data.

We do not give the log to other parties, and we do not use it to make a profile of you.

## No cookies, no tracking

- The website sets no cookies.
- The website loads no tracking scripts, no analytics service and no files from other servers. The fonts and the images come from this server.
- The light and dark theme button saves your choice in the local storage of your browser. The choice stays in your browser and goes to no server.

The link to GitHub goes to another website. GitHub has its own privacy policy.

## Your rights

Under the GDPR you have the right to:

- Get access to the data about you.
- Correct data that is wrong.
- Ask us to delete the data about you.
- Limit how we use your data.
- Object to the use of your data. The log uses legitimate interest, so you can object at any time.

To use a right, write to privacy@kenweave.com. To find your lines in the log, we need your IP address and the time of your visit. You also have the right to complain to a data protection authority.
