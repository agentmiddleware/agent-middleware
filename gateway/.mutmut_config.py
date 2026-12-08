def pre_mutation(context):
    """Only mutate app/services/signing_keys.py"""
    if context.filename != "app/services/signing_keys.py":
        context.skip = True
