from .belo_capabilities import (
    CAPABILITIES, CURRENCY, POSITIVE, PREVIEWS, VAULT, arguments_for, descriptor, option_field, reference,
    string_field, text_value,
)


NAME = string_field(text_value, "Short synthetic name or label.", maxLength=100)
EXTRA = {
    "belo_get_balances": ("account:read", "Read available test balances.", {}),
    "belo_simulate_deposit": ("staging:simulate", "Credit a fictitious incoming deposit for this staging account.",
                              {"currency": CURRENCY, "amount": POSITIVE}),
    "belo_preview_create_vault": ("vaults:write", "Create a named savings vault after owner review.",
                                  {"name": NAME, "currency": CURRENCY}),
    "belo_preview_fund_vault": ("vaults:write", "Move wallet funds into the specified vault after owner review.",
                                {"vaultId": VAULT, "amount": POSITIVE}),
    "belo_preview_withdraw_vault": ("vaults:write", "Move funds from the specified vault back to the wallet after owner review.",
                                    {"vaultId": VAULT, "amount": POSITIVE}),
    "belo_list_cards": ("cards:read", "Show the synthetic debit card and its current status.", {}),
    "belo_preview_set_card_status": ("cards:write", "Prepare to freeze or reactivate the synthetic debit card.",
                                     {"status": option_field(("active", "frozen"), "Requested card status.")}),
    "belo_create_collection_link": ("payments:write", "Issue a single-use collection link only for the staging simulator. "
                                    "It expires in 24 hours and creates no debit or credit.",
                                    {"currency": CURRENCY, "amount": POSITIVE}),
    "belo_list_collection_links": ("payments:read", "Show the latest collection links issued by this synthetic merchant.", {}),
    "belo_preview_pay_collection_link": ("payments:write", "Prepare payment of the other synthetic merchant's link. "
                                         "The payer must review and approve the quoted terms.",
                                         {"transactionId": string_field(reference, "The UUID in a simulated collection link.", format="uuid")}),
    "belo_list_payments": ("payments:read", "Read the latest settled synthetic merchant payments.", {}),
    "belo_preview_payment": ("payments:write", "Prepare a synthetic merchant payment for owner review.",
                             {"merchant": NAME, "currency": CURRENCY, "amount": POSITIVE}),
    "belo_list_end_users": ("end-users:read", "Read fictional end users registered by this account.", {}),
    "belo_preview_create_end_user": ("end-users:write", "Prepare registration of a fictional end user.",
                                     {"name": NAME}),
}
STAGING_PREVIEWS = PREVIEWS | frozenset(name for name in EXTRA if name.startswith("belo_preview_"))
STAGING_READS = (CAPABILITIES.keys() | EXTRA.keys()) - STAGING_PREVIEWS - {"belo_get_balances"}
SCOPES = {**CAPABILITIES, **{name: entry[0] for name, entry in EXTRA.items()}}


def catalog():
    tools = []
    for name, scope in SCOPES.items():
        if name in EXTRA:
            _, description, fields = EXTRA[name]
            schema = {"type": "object", "additionalProperties": False, "required": list(fields),
                      "properties": {key: rule[1] for key, rule in fields.items()}}
            item = {"name": name, "description": description, "inputSchema": schema}
        else:
            item = descriptor(name)
        item["annotations"] = {"readOnlyHint": name not in STAGING_PREVIEWS and name not in ("belo_simulate_deposit", "belo_create_collection_link"),
                               "destructiveHint": False}
        item["_meta"] = {"stagingScope": scope, "synthetic": True}
        tools.append(item)
    return tools


def checked_arguments(name, args):
    if name not in EXTRA:
        return arguments_for(name, args)
    fields = EXTRA[name][2]
    if not isinstance(args, dict) or args.keys() != fields.keys():
        raise ValueError("Specify the required staging tool arguments.")
    return {key: rule[0](args[key]) for key, rule in fields.items()}
