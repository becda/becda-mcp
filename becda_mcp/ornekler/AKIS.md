# Example flow: foreign invoice to ERP

1. A foreign invoice (PDF or JSON) arrives. The AI agent reads it and extracts the fields
   (supplier tax id, unit, VAT rate) and, if useful, a short line text.
2. The agent calls `becda_predict` with those fields. The MCP server maps aliases to your
   field names, cleans values, hashes the supplier id with your salt, and asks Becda.
3. Becda returns a suggested code, `auto_approved`, and a `reason`.
4. If `auto_approved` is true, the agent hands the record on for processing.
5. If `auto_approved` is false, the agent shows the suggestion and the reason to a person
   (`becda_explain` writes a plain sentence for that). The person confirms or corrects the
   code in the ERP.
6. The ERP, not the agent, then calls `/v2/learn` with a full-access key. That is the only
   way Becda learns. The agent holds a read-only key and cannot write.
