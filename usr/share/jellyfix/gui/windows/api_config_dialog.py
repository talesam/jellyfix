#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# gui/windows/api_config_dialog.py - API Configuration dialog
#

"""
API Configuration dialog for TMDB key management.
"""

import threading

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, GLib, Gtk

from ...utils.logger import get_logger
from ...utils.i18n import _
from ...utils.config import get_config
from ...utils.config_manager import ConfigManager
from .dialog_signals import connect_to_dialog


class APIConfigDialog(Adw.Dialog):
    """API Configuration dialog"""

    def __init__(self):
        """Initialize API configuration dialog."""
        super().__init__()

        self.logger = get_logger()
        self.config_manager = ConfigManager()

        # Window properties
        self.set_title(_("API Configuration"))
        self.set_content_width(660)
        self.set_content_height(680)

        # Build UI
        self._build_ui()

    def _build_ui(self):
        """Build dialog UI"""
        # Main box
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)

        # Header bar
        header = Adw.HeaderBar()
        main_box.append(header)

        # Scrolled window
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_vexpand(True)
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        # Preferences page
        self.prefs_page = Adw.PreferencesPage()

        # TMDB Configuration group
        tmdb_group = Adw.PreferencesGroup(
            title=_("TMDB Configuration"),
            description=_("Configure The Movie Database API key")
        )

        # Current status row
        self.status_row = Adw.ActionRow(
            title=_("TMDB API Key"),
            subtitle=self._tmdb_status()
        )
        tmdb_group.add(self.status_row)

        # Config file path row
        config_path = str(self.config_manager.get_config_path())
        config_row = Adw.ActionRow(
            title=_("Config file"),
            subtitle=config_path
        )
        tmdb_group.add(config_row)

        self.prefs_page.add(tmdb_group)

        # OpenSubtitles Configuration group
        os_group = Adw.PreferencesGroup(
            title=_("OpenSubtitles Login"),
            description=_("A free opensubtitles.com account is required to "
                         "download subtitles (searching works without it)")
        )

        os_status = self._opensubtitles_status(get_config().opensubtitles_accounts)
        self.os_status_row = Adw.ActionRow(
            title=_("Accounts"),
            subtitle=os_status
        )
        os_group.add(self.os_status_row)

        # Configure login button
        os_configure_row = Adw.ActionRow(
            title=_("Add OpenSubtitles Account"),
            subtitle=_("Accounts rotate automatically when a daily limit is reached")
        )
        os_configure_button = Gtk.Button(label=_("Configure"), valign=Gtk.Align.CENTER)
        os_configure_button.add_css_class("suggested-action")
        connect_to_dialog(os_configure_button, "clicked", APIConfigDialog._on_configure_opensubtitles)
        os_configure_row.add_suffix(os_configure_button)
        os_group.add(os_configure_row)

        # Test login button
        os_test_row = Adw.ActionRow(
            title=_("Test OpenSubtitles Accounts"),
            subtitle=_("Verify all configured credentials")
        )
        os_test_button = Gtk.Button(label=_("Test"), valign=Gtk.Align.CENTER)
        connect_to_dialog(os_test_button, "clicked", APIConfigDialog._on_test_opensubtitles)
        os_test_row.add_suffix(os_test_button)
        os_group.add(os_test_row)

        # Remove login button
        os_remove_row = Adw.ActionRow(
            title=_("Remove OpenSubtitles Accounts"),
            subtitle=_("Delete all stored credentials")
        )
        os_remove_button = Gtk.Button(label=_("Remove"), valign=Gtk.Align.CENTER)
        os_remove_button.add_css_class("destructive-action")
        connect_to_dialog(os_remove_button, "clicked", APIConfigDialog._on_remove_opensubtitles)
        os_remove_row.add_suffix(os_remove_button)
        os_group.add(os_remove_row)

        # Create account help
        os_help_row = Adw.ActionRow(
            title=_("Create a free account"),
            subtitle="https://www.opensubtitles.com/newuser"
        )
        os_help_button = Gtk.Button(label=_("Open"), valign=Gtk.Align.CENTER)
        connect_to_dialog(os_help_button, "clicked", APIConfigDialog._on_opensubtitles_signup)
        os_help_row.add_suffix(os_help_button)
        os_group.add(os_help_row)

        self.prefs_page.add(os_group)

        # Actions group
        actions_group = Adw.PreferencesGroup(
            title=_("Actions")
        )

        # Configure key button
        configure_row = Adw.ActionRow(
            title=_("Configure TMDB API Key"),
            subtitle=_("Enter your TMDB API key")
        )
        configure_button = Gtk.Button(
            label=_("Configure"),
            valign=Gtk.Align.CENTER
        )
        configure_button.add_css_class("suggested-action")
        connect_to_dialog(configure_button, "clicked", APIConfigDialog._on_configure_clicked)
        configure_row.add_suffix(configure_button)
        actions_group.add(configure_row)

        # View key button
        view_row = Adw.ActionRow(
            title=_("View Current Key"),
            subtitle=_("Show masked API key")
        )
        view_button = Gtk.Button(
            label=_("View"),
            valign=Gtk.Align.CENTER
        )
        connect_to_dialog(view_button, "clicked", APIConfigDialog._on_view_clicked)
        view_row.add_suffix(view_button)
        actions_group.add(view_row)

        # Test connection button
        test_row = Adw.ActionRow(
            title=_("Test TMDB Connection"),
            subtitle=_("Verify API key is working")
        )
        test_button = Gtk.Button(
            label=_("Test"),
            valign=Gtk.Align.CENTER
        )
        connect_to_dialog(test_button, "clicked", APIConfigDialog._on_test_clicked)
        test_row.add_suffix(test_button)
        actions_group.add(test_row)

        # Remove key button
        remove_row = Adw.ActionRow(
            title=_("Remove TMDB Key"),
            subtitle=_("Delete stored API key")
        )
        remove_button = Gtk.Button(
            label=_("Remove"),
            valign=Gtk.Align.CENTER
        )
        remove_button.add_css_class("destructive-action")
        connect_to_dialog(remove_button, "clicked", APIConfigDialog._on_remove_clicked)
        remove_row.add_suffix(remove_button)
        actions_group.add(remove_row)

        self.prefs_page.add(actions_group)

        # Help group
        help_group = Adw.PreferencesGroup(
            title=_("Help")
        )

        # How to get key button
        help_row = Adw.ActionRow(
            title=_("How to Get TMDB API Key"),
            subtitle=_("Step-by-step tutorial")
        )
        help_button = Gtk.Button(
            label=_("Tutorial"),
            valign=Gtk.Align.CENTER
        )
        connect_to_dialog(help_button, "clicked", APIConfigDialog._on_help_clicked)
        help_row.add_suffix(help_button)
        help_group.add(help_row)

        self.prefs_page.add(help_group)

        # Add to scrolled window
        scrolled.set_child(self.prefs_page)
        main_box.append(scrolled)

        # Wrap in a ToastOverlay so feedback shows INSIDE this modal dialog,
        # not behind it on the main window (where the user can't see it).
        self.toast_overlay = Adw.ToastOverlay()
        self.toast_overlay.set_child(main_box)

        # Set content
        self.set_child(self.toast_overlay)

    def _toast(self, message: str):
        """Show a toast inside this dialog."""
        self.toast_overlay.add_toast(Adw.Toast(title=message, use_markup=False))

    @staticmethod
    def _tmdb_status():
        """Describe the key the pipeline uses, which may come from the environment."""
        config = get_config()
        if not config.tmdb_api_key:
            return _("✗ Not configured")
        if config.tmdb_api_key_from_env:
            return _("✓ Set by the TMDB_API_KEY environment variable")
        return _("✓ Configured")

    @staticmethod
    def _opensubtitles_status(accounts):
        """Build a compact account summary without exposing passwords."""
        if not accounts:
            return _("✗ Not configured")
        usernames = ", ".join(account['username'] for account in accounts)
        return _("✓ OpenSubtitles accounts: %(users)s") % {'users': usernames}

    def _on_configure_clicked(self, button):
        """Handle configure button click"""
        dialog = Adw.AlertDialog(
            heading=_("Configure TMDB API Key"),
            body=_("Enter your TMDB API key below")
        )

        # Add entry row
        entry = Gtk.Entry()
        entry.set_placeholder_text(_("Paste API key here"))
        entry.set_visibility(True)

        dialog.set_extra_child(entry)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("save", _("Save"))
        dialog.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)

        def on_response(dialog, response):
            if response == "save":
                api_key = entry.get_text().strip()
                if api_key:
                    self.config_manager.set_tmdb_api_key(api_key)
                    self.logger.success("TMDB key saved")

                    config = get_config()
                    if config.tmdb_api_key_from_env:
                        self._toast(_("API key saved; TMDB_API_KEY from the "
                                      "environment stays in use"))
                    else:
                        config.tmdb_api_key = api_key
                        self._toast(_("API key saved successfully"))
                    self.status_row.set_subtitle(self._tmdb_status())

        dialog.connect("response", on_response)
        dialog.present(self)

    def _on_configure_opensubtitles(self, button):
        """Handle OpenSubtitles login configuration"""
        dialog = Adw.AlertDialog(
            heading=_("Add OpenSubtitles Account"),
            body=_("Enter an opensubtitles.com username and password.\n"
                   "⚠ Use your USERNAME, not your e-mail address.")
        )

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)

        user_entry = Gtk.Entry()
        user_entry.set_placeholder_text(_("Username (not e-mail)"))
        box.append(user_entry)

        pass_entry = Gtk.Entry()
        pass_entry.set_placeholder_text(_("Password"))
        pass_entry.set_visibility(False)
        pass_entry.set_input_purpose(Gtk.InputPurpose.PASSWORD)
        box.append(pass_entry)

        # Toggle password visibility
        show_check = Gtk.CheckButton(label=_("Show password"))
        show_check.connect("toggled", lambda c: pass_entry.set_visibility(c.get_active()))
        box.append(show_check)

        dialog.set_extra_child(box)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("save", _("Save"))
        dialog.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)

        def on_response(dialog, response):
            if response == "save":
                username = user_entry.get_text().strip()
                password = pass_entry.get_text()
                if username and password:
                    self.config_manager.set_opensubtitles_credentials(username, password)
                    config = get_config()
                    config.load_opensubtitles_accounts(self.config_manager)
                    self.os_status_row.set_subtitle(
                        self._opensubtitles_status(config.opensubtitles_accounts))
                    self._toast(_("OpenSubtitles account saved"))
                else:
                    self._toast(_("Username and password are both required"))

        dialog.connect("response", on_response)
        dialog.present(self)

    def _on_remove_opensubtitles(self, button):
        """Handle OpenSubtitles login removal"""
        dialog = Adw.AlertDialog(
            heading=_("Remove All OpenSubtitles Accounts?"),
            body=_("This will delete all stored credentials. You will not be "
                   "able to download from opensubtitles.com until you configure it again.")
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("remove", _("Remove"))
        dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)

        def on_response(dialog, response):
            if response == "remove":
                self.config_manager.remove_opensubtitles_credentials()
                config = get_config()
                config.load_opensubtitles_accounts(self.config_manager)
                self.os_status_row.set_subtitle(
                    self._opensubtitles_status(config.opensubtitles_accounts))
                if config.opensubtitles_accounts:
                    self._toast(_("Saved accounts removed; the account from the "
                                  "environment stays in use"))
                else:
                    self._toast(_("OpenSubtitles accounts removed"))

        dialog.connect("response", on_response)
        dialog.present(self)

    def _on_opensubtitles_signup(self, button):
        """Open the opensubtitles.com signup page in the browser"""
        def on_launched(launcher, result):
            try:
                launcher.launch_finish(result)
            except GLib.Error as error:
                self._toast(_("Could not open the page: %s") % error.message)

        Gtk.UriLauncher.new("https://www.opensubtitles.com/newuser").launch(
            self.get_root(), None, on_launched
        )

    def _on_test_opensubtitles(self, button):
        """Log in to every opensubtitles.com account to verify it, off the main loop."""
        accounts = get_config().opensubtitles_accounts
        if not accounts:
            self._toast(_("Add an account first"))
            return

        button.set_sensitive(False)
        self._toast(_("Testing accounts…"))

        def test():
            from ...core.subtitle_manager import SubtitleManager

            manager = SubtitleManager()
            failures = []
            try:
                for account in accounts:
                    ok, message = manager.test_opensubtitles_login(
                        account['username'], account['password']
                    )
                    if not ok:
                        failures.append(f"{account['username']}: {message}")
            finally:
                GLib.idle_add(button.set_sensitive, True)
            GLib.idle_add(self._on_opensubtitles_tested, accounts, failures)

        threading.Thread(target=test, daemon=True).start()

    def _on_opensubtitles_tested(self, accounts, failures):
        if not failures:
            self.os_status_row.set_subtitle(self._opensubtitles_status(accounts))
            self._toast(_("✓ All OpenSubtitles accounts are valid"))
        else:
            message = "; ".join(failures)
            self.logger.error(f"OpenSubtitles account test failed: {message}")
            self._toast("✗ " + (_("Account test failed: %s") % message))
        return GLib.SOURCE_REMOVE

    def _on_view_clicked(self, button):
        """Handle view button click"""
        config = get_config()
        key = config.tmdb_api_key

        if key:
            # Mask key
            masked_key = f"{key[:4]}...{key[-4:]}" if len(key) > 8 else "***"
            if config.tmdb_api_key_from_env:
                source = _("Read from the TMDB_API_KEY environment variable")
            else:
                source = f"{_('Full key stored in')}: {self.config_manager.get_config_path()}"

            dialog = Adw.AlertDialog(
                heading=_("Current TMDB API Key"),
                body=f"{_('Masked key')}: {masked_key}\n\n{source}"
            )
        else:
            dialog = Adw.AlertDialog(
                heading=_("No API Key"),
                body=_("No TMDB API key configured yet")
            )

        dialog.add_response("ok", _("OK"))
        dialog.present(self)

    def _on_test_clicked(self, button):
        """Search TMDB with the configured key, off the main loop."""
        if not get_config().tmdb_api_key:
            dialog = Adw.AlertDialog(
                heading=_("No API Key"),
                body=_("Please configure TMDB API key first")
            )
            dialog.add_response("ok", _("OK"))
            dialog.present(self)
            return

        button.set_sensitive(False)
        self._toast(_("Testing connection…"))

        # MetadataFetcher reports TMDB and network errors as no result.
        def test():
            from ...core.metadata import MetadataFetcher

            try:
                result = MetadataFetcher().search_movie("The Matrix", 1999)
            finally:
                GLib.idle_add(button.set_sensitive, True)
            GLib.idle_add(self._on_tmdb_tested, result)

        threading.Thread(target=test, daemon=True).start()

    def _on_tmdb_tested(self, result):
        if result:
            dialog = Adw.AlertDialog(
                heading=_("✓ Connection Successful"),
                # O placeholder fica FORA da string traduzível: o fluxo de
                # tradução automática descartava o "{}" no msgstr e o
                # msgfmt rejeitava o arquivo inteiro ("a format
                # specification for argument '0' doesn't exist in
                # 'msgstr'"), invalidando o .mo de 18 idiomas.
                body=(
                    _("TMDB API key is working correctly!")
                    + "\n\n"
                    + _("Test search returned:")
                    + f" {result.title}"
                ),
            )
        else:
            dialog = Adw.AlertDialog(
                heading=_("⚠ Connection Failed"),
                body=_("Could not fetch data from TMDB. Please check your API key.")
            )
        dialog.add_response("ok", _("OK"))
        # The dialog may have been closed while the test ran.
        if self.get_root() is not None:
            dialog.present(self)
        return GLib.SOURCE_REMOVE

    def _on_remove_clicked(self, button):
        """Handle remove button click"""
        dialog = Adw.AlertDialog(
            heading=_("Remove API Key?"),
            body=_("This will delete your stored TMDB API key. You will need to configure it again.")
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("remove", _("Remove"))
        dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)

        def on_response(dialog, response):
            if response == "remove":
                self.config_manager.remove_tmdb_api_key()
                self.logger.info("TMDB key removed")

                config = get_config()
                if config.tmdb_api_key_from_env:
                    self._toast(_("API key removed; TMDB_API_KEY from the "
                                  "environment stays in use"))
                else:
                    config.tmdb_api_key = ""
                    self._toast(_("API key removed"))
                self.status_row.set_subtitle(self._tmdb_status())

        dialog.connect("response", on_response)
        dialog.present(self)

    def _on_help_clicked(self, button):
        """Handle help button click"""
        help_text = _("""How to Get TMDB API Key:

1. Go to https://www.themoviedb.org/signup
2. Create a free account
3. Go to Settings → API
4. Request an API key (choose "Developer" option)
5. Fill in the required information
6. Copy the API Key (v3 auth)
7. Paste it in Jellyfix

The API key is free and allows you to:
• Fetch movie and TV show metadata
• Download posters and backdrops
• Get accurate titles and release dates
• Organize your library with TMDB IDs""")

        dialog = Adw.AlertDialog(
            heading=_("How to Get TMDB API Key"),
            body=help_text
        )
        dialog.add_response("ok", _("OK"))
        dialog.present(self)
