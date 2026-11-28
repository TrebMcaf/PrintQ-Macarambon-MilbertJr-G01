/*
 * PrintQ: ignore a second submit of the same form (double click or double tap).
 * Nothing is disabled before the browser reads the form, so the clicked button's value is still sent.
 * The server also refuses duplicates; this only stops the extra request.
 */
(function () {
  'use strict';

  document.addEventListener('submit', function (event) {
    var form = event.target;
    // A cancelled confirm() dialog has already stopped the submit.
    if (event.defaultPrevented || String(form.getAttribute('method')).toLowerCase() !== 'post') { return; }
    if (form.getAttribute('data-sent') === '1') {
      event.preventDefault();
      return;
    }
    form.setAttribute('data-sent', '1');
    form.setAttribute('aria-busy', 'true');
  });

  // The Back button restores the page as it was left: allow the form to be sent again.
  window.addEventListener('pageshow', function () {
    var forms = document.querySelectorAll('form[data-sent]');
    for (var i = 0; i < forms.length; i++) {
      forms[i].removeAttribute('data-sent');
      forms[i].removeAttribute('aria-busy');
    }
  });
})();
