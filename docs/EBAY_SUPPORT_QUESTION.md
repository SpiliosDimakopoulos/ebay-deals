# Question to eBay Developer Support (owner sends it; PLAN §12 A3)

Where: https://developer.ebay.com/my/support/tickets (category: API / Buy APIs / Browse).

---

Subject: Account-deletion exemption — is a 24 h listing cache compatible?

Hello,

My production keyset uses the Marketplace Account Deletion exemption ("not persisting eBay user data"). The application is a private,
single-user tool that calls only the Browse API (`item_summary/search`, `item/{id}`) with an application token, to find listings that
ship to Greece. It never stores any seller or buyer data (no username, feedback, user IDs or legal info), never places bids or orders,
and links to `itemWebUrl` for any purchase made on eBay.

To avoid re-sending the same listing, it keeps:
1. listing fields (title, price, shipping cost to GR, image URL, item URL) for at most 24 hours, deleted earlier if the listing ends;
2. a one-way hash of the item ID for 30 days (deduplication only);
3. no price history of eBay listings.
Anything shown to the user is refreshed with `getItem` less than 6 hours before it is displayed (ALA 8.1.3).

Questions:
1. Is this compatible with the account-deletion exemption, or should I subscribe to the deletion notifications instead?
2. Is this personal, non-commercial use of the Browse API allowed under my current keyset, or do I need to join the eBay Partner Network?

Thank you.
