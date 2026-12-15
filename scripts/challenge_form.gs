// ---------------- EDIT THESE before running
var FORM_TITLE = 'DeeCTF – Challenge Submission';
// Track names exactly as created at Admin -> Tracks. Keep 'All' (= every track).
// Example with tracks: ['Beginner', 'Advanced', 'All']
var TRACKS = ['All'];
var FLAG_EXAMPLE = 'DeeCTF';  // flag prefix shown in examples; any word{...} is accepted

/**
 * Creates the challenge submission Google Form (title: FORM_TITLE), with a linked
 * response Sheet. Run it ONCE:
 *
 *   1. Open https://script.google.com -> New project -> paste this whole file.
 *   2. Click Run (function createChallengeForm), allow the permissions it asks for.
 *   3. View -> Logs (or "Execution log") shows the form link for authors,
 *      the edit link for you, and the response Sheet link.
 *
 * Responses: open the Sheet -> File -> Download -> CSV, then on the server:
 *   python3 scripts/form_to_yml.py responses.csv --out <Challenges folder>
 *
 * IMPORTANT: form_to_yml.py finds answers by the QUESTION TITLES below
 * (the CSV column headers). If you edit a title in the form, edit the same
 * title in CTFd/bulk_upload/ymlform.py (TITLES dict) too. Help texts can change freely.
 */
function createChallengeForm() {
  var tracks = TRACKS.indexOf('All') < 0 ? TRACKS.concat(['All']) : TRACKS;
  var form = FormApp.create(FORM_TITLE);
  form.setDescription(
    'One response per challenge. Resubmitting with the same Folder name replaces your earlier answers.\n' +
    'Read the sample challenge README first. Flag format: any word{...}, e.g. ' + FLAG_EXAMPLE + '{...}');
  form.setCollectEmail(true);
  form.setProgressBar(true);

  var num = function (min, max) {
    return FormApp.createTextValidation().requireNumberBetween(min, max)
      .setHelpText('Number between ' + min + ' and ' + max).build();
  };
  var re = function (pattern, help) {
    return FormApp.createTextValidation().requireTextMatchesPattern(pattern).setHelpText(help).build();
  };
  var text = function (title, help, required, validation) {
    var q = form.addTextItem().setTitle(title).setHelpText(help).setRequired(required);
    if (validation) q.setValidation(validation);
    return q;
  };
  var para = function (title, help, required) {
    return form.addParagraphTextItem().setTitle(title).setHelpText(help).setRequired(required);
  };
  var list = function (title, help, choices) {
    return form.addListItem().setTitle(title).setHelpText(help).setChoiceValues(choices).setRequired(true);
  };

  // ---------------- Section 1: basics (everyone)
  text('Author name', 'Shown to players.', true);
  text('Folder name', 'Exactly the name of your challenge folder/zip: <category>-<short-name>, ' +
       'lowercase, digits and dashes. Example: web-harbour-manifest', true,
       re('^[a-z0-9]+(-[a-z0-9]+)+$', 'lowercase-with-dashes, e.g. web-harbour-manifest'));
  text('Challenge name', 'Title on the challenge board. Example: The Harbourmaster\'s Manifest', true);
  list('Category', '', ['Web', 'Crypto', 'Pwn', 'Reverse', 'Forensics', 'OSINT', 'Misc']);
  list('Track', 'Which track sees it. All = every track.', tracks);
  list('Difficulty', '', ['Easy', 'Medium', 'Hard']);
  para('Description', 'What players read (Markdown allowed). Say WHAT to do, not HOW. ' +
       'Container challenges: do NOT write a URL (each team gets its own link).', true);
  text('Initial points', 'Suggested: easy 100-200, medium 300-400, hard 500.', true, num(10, 1000));
  text('Decay', 'Points lost per solve (linear).', true, num(0, 500));
  text('Minimum points', 'Points never drop below this.', true, num(0, 1000));
  text('Max attempts', '0 = unlimited.', true, num(0, 1000));

  var kind = form.addMultipleChoiceItem().setTitle('Challenge kind').setRequired(true)
    .setHelpText('Container = CTFd starts your Docker image once per team. File-only = players download files.');

  // ---------------- Section 2a: container only
  var pContainer = form.addPageBreakItem().setTitle('Container details');
  text('Internal port', 'Port your app listens on INSIDE the container (Dockerfile EXPOSE). Example: 5000', true,
       num(1, 65535));
  list('Connection type', 'http/https = clickable link, tcp = "nc host port", ssh = ssh command.',
       ['http', 'https', 'tcp', 'ssh']);
  text('Flag pattern', 'Must contain <ran_N> (N ≥ 8) so every team gets its own flag. ' +
       'Example: ' + FLAG_EXAMPLE + '{1d0r_m4n1f3st_<ran_12>}', true,
       re('^[^{}\\s]+\\{[^{}]*<ran_([89]|[1-9][0-9])>[^{}]*\\}$',
          FLAG_EXAMPLE + '{...<ran_12>...}, with <ran_N> where N ≥ 8'));

  // ---------------- Section 2b: file-only
  var pFile = form.addPageBreakItem().setTitle('File-only details');
  text('Static flag', 'The one flag for everyone. Example: ' + FLAG_EXAMPLE + '{r0t13_th3n_b4s364_ahoy}', true,
       re('^[^{}\\s]+\\{[^{}]+\\}$', 'any word{...}, e.g. ' + FLAG_EXAMPLE + '{...}'));
  list('Flag case', '', ['Case sensitive', 'Case insensitive']);

  // ---------------- Section 3: rest (everyone)
  var pRest = form.addPageBreakItem().setTitle('Files, hints, tags');
  pFile.setGoToPage(pRest);  // after the container section, skip the file-only section
  kind.setChoices([kind.createChoice('Container (per-team instance)', pContainer),
                   kind.createChoice('File-only (download)', pFile)]);

  para('Player files', 'Files players download, one per line, as paths inside your folder (must be in dist/). ' +
       'Example: dist/harbour_notice.txt. Leave empty if none.', false);
  for (var i = 1; i <= 3; i++) {
    para('Hint ' + i, 'Optional. Order from vague to almost-spoiler.', false);
    text('Hint ' + i + ' cost', 'Points the team pays to see hint ' + i + ' (0 = free). Leave empty if no hint.',
         false, num(0, 1000));
  }
  text('Tags', 'Visible to players, comma separated. Example: easy, web', false);
  text('Topics', 'Admins only, comma separated (the skill). Example: IDOR, access control', false);
  para('Canary flags', 'Fake/decoy flags in your challenge, one per line (used to catch cheaters). Leave empty if none.',
       false);
  para('Notes for organizers', 'Anything we should know: resources, special deployment, known issues.', false);

  // ---------------- responses -> Sheet
  var sheet = SpreadsheetApp.create(FORM_TITLE + ' (responses)');
  form.setDestination(FormApp.DestinationType.SPREADSHEET, sheet.getId());

  Logger.log('Form for authors: ' + form.getPublishedUrl());
  Logger.log('Edit form:        ' + form.getEditUrl());
  Logger.log('Responses Sheet:  ' + sheet.getUrl());
}
