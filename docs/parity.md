# Parity with the previous servers

Built 2026-12-13 to track progress towards retiring the previous servers. Those are a `taylorwilsdon/google_workspace_mcp` v2.1.1 fork (71 tools, one instance per account) and a separate Google Contacts server (People API, 10 tools, full-field write).

**Route** says how this server provides each tool:
- `native` means direct Google REST API calls, written here.
- `hosted <tool>` means a mirror of that tool on Google's hosted MCP server, with the account selector added.
- `compat` means one of the old names, mapped onto a hosted or native tool.

**Hosted tool lists**, from `tools/list` on 2026-12-13 (no auth needed):

| Endpoint | Tools |
|---|---|
| `drivemcp` | add_comment_reply, copy_file, create_file, download_file_content, get_file_metadata, get_file_permissions, get_shared_drive_metadata, list_file_revisions, list_recent_files, list_shared_drives, read_file_content, request_access, resolve_comment_thread, search_files, share_file, trash_file, update_file, upload_file_revision |
| `calendarmcp` | list_events, get_event, list_calendars, suggest_time, create_event, update_event, delete_event, respond_to_event, search_events |
| `docsmcp` | read_doc, update_doc |
| `sheetsmcp` | get_values, get_spreadsheet, update_spreadsheet, update_values, update_formulas, insert_dimension, copy_sheet_to_another_spreadsheet, batch_clear_values, append_values |
| `slidesmcp` | read_presentation, read_slide_page, read_slide_page_thumbnail, update_presentation |
| `tasksmcp` | list_task_lists, list_tasks, get_task, create_task, update_task, delete_task, undelete_task, complete_task, uncomplete_task |
| `people.googleapis.com/mcp/v1` | search_directory_people, search_contacts, get_user_profile (read only, so contact writes must be native) |

Status: **done** = released or merged with tests; **planned** = route chosen; **open** = route not decided.

## Gmail

| Old tool | Route | Status |
|---|---|---|
| search_gmail_messages | hosted search_threads | done (v1.00) |
| send_gmail_message, draft_gmail_message | native (RTL guard, signatures) | done (v1.01) |
| get_gmail_message_content, get_gmail_messages_content_batch, get_gmail_thread_content | native | done (v1.01) |
| get_gmail_threads_content_batch | native | done (phase 3) |
| get_gmail_attachment_content | native, per-user file store | done (v1.01) |
| batch_delete_gmail_messages, delete_gmail_messages_by_query | native | done (v1.01); `confirm=true` not live-tested |
| list_gmail_labels, manage_gmail_label | native | done (phase 3) |
| modify_gmail_message_labels, batch_modify_gmail_message_labels | native | done (phase 3) |
| list_gmail_filters, manage_gmail_filter | native | done (phase 3) |
| (new) update_gmail_draft | native | done (v1.01) |

## Drive

| Old tool | Route | Status |
|---|---|---|
| search_drive_files | hosted search_files | planned |
| list_drive_items | hosted search_files (`'<folder>' in parents`) / list_shared_drives | planned |
| get_drive_file_content | hosted read_file_content | planned |
| get_drive_file_download_url | native, per-user file store | done (v1.01) |
| create_drive_file (from content or URL, shared drives) | native | planned (the hosted create_file does not fetch URLs) |
| create_drive_folder | hosted create_file (folder MIME) | planned |
| copy_drive_file | hosted copy_file | planned |
| update_drive_file | hosted update_file | planned |
| get_drive_file_permissions | hosted get_file_permissions | planned |
| manage_drive_access, set_drive_file_permissions | hosted share_file + native for link sharing and removal | open |
| get_drive_shareable_link, check_drive_file_public_access | native (files.get webViewLink, permissions) | planned |
| import_to_google_doc, import_to_google_sheets | native (upload with conversion) | planned |

## Calendar

| Old tool | Route | Status |
|---|---|---|
| list_calendars | hosted list_calendars | planned |
| get_events | hosted list_events / get_event / search_events | planned |
| manage_event (create, update, delete) | hosted create_event / update_event / delete_event | planned (check attendee invites and RTL descriptions) |
| query_freebusy | hosted suggest_time, or native freebusy | open |
| create_calendar | native | planned |

## Docs, Sheets, Slides

| Old tool | Route | Status |
|---|---|---|
| get_doc_content, get_doc_as_markdown, inspect_doc_structure | hosted read_doc | planned |
| create_doc | hosted create_file (Docs MIME) + update_doc | planned |
| modify_doc_text, batch_update_doc, find_and_replace_doc, insert_doc_elements, insert_doc_image | hosted update_doc, native batchUpdate where it is not enough | open |
| export_doc_to_pdf | native (Drive export) | planned |
| search_docs, list_docs_in_folder | hosted search_files | planned |
| list_document_comments, manage_document_comment | native (Drive comments) | open |
| read_sheet_values, modify_sheet_values | hosted get_values / update_values / batch_clear_values | planned |
| create_spreadsheet, create_sheet, manage_sheet_tab, format_sheet_range, move_sheet_rows | hosted update_spreadsheet (batchUpdate) | open |
| get_spreadsheet_info, list_spreadsheets | hosted get_spreadsheet / search_files | planned |
| append_table_rows, create_table_with_data, list_sheet_tables | hosted append_values / update_spreadsheet | open |
| list_spreadsheet_comments, manage_spreadsheet_comment | native (Drive comments) | open |
| (Slides) | hosted read_presentation / update_presentation | planned (exposed under the Google names) |

## Tasks

| Old tool | Route | Status |
|---|---|---|
| list_task_lists, get_task_list, list_tasks, get_task | hosted | planned |
| manage_task | hosted create_task / update_task / delete_task / complete_task | planned |
| manage_task_list | native (hosted has no list create or delete) | planned |

## Contacts (previous Google Contacts server)

| Old tool | Route | Status |
|---|---|---|
| search_contacts, get_contact, list_contacts, get_other_contacts | native People API (full fields) | planned |
| create_contact, update_contact, delete_contact, set_custom_field | native People API | planned |
| search_directory, list_workspace_users | hosted search_directory_people / native | planned |

## Not ported

- `start_google_auth`: auth is the `gwmp auth` CLI.
- Admin console settings with no API, such as content-compliance or routing rules that rewrite the envelope recipient: these are done by a browser-driven skill, not by this server. See DESIGN.md, "Skills and plugin".
