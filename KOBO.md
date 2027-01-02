# Kobo setup

Sync a Kobo's built-in reader with PageKeeper through [Grimmory](https://github.com/grimmory-tools/grimmory). Grimmory sends EPUBs to the Kobo and receives your reading position. PageKeeper syncs that position with your audiobook and other readers.

If you already read in KOReader on your Kobo, use the [KOReader setup](FULL-INSTALLATION-GUIDE.md#koreader-kosync) instead.

You need:

- PageKeeper and Grimmory running
- A Kobo signed in to a Kobo account and connected to Wi-Fi
- A Grimmory address the Kobo can reach, such as `http://192.168.1.20:6060`
- A USB cable and a computer
- Books in EPUB format

## 1. Turn on Kobo sync in Grimmory

1. Sign in to Grimmory with the account you will use for reading. Open the address the Kobo will use, not `localhost`.
2. Open **Settings > Devices** and find **Kobo Integration Configuration**.
3. Turn on **Enable Kobo Sync**. Grimmory creates a shelf named **Kobo**.
4. Under **Administrator Settings**, check that **Convert to KEPUB** is on. Your position can't sync from PageKeeper to the Kobo without it.
5. Copy the **Kobo API Path**. It contains your private token, so don't share it.

If you don't see the Kobo settings, ask a Grimmory admin to give your account the **Kobo Sync** permission.

## 2. Point the Kobo at Grimmory

1. Connect the Kobo to your computer by USB and tap **Connect** on the Kobo.
2. Show hidden files. On a Mac, press **Command + Shift + .** in Finder. On Windows, choose **View > Show > Hidden items** in File Explorer.
3. On the Kobo drive, open `.kobo/Kobo`. Copy `Kobo eReader.conf` to your computer as a backup.
4. Open the original `Kobo eReader.conf` in a plain text editor.
5. Find `api_endpoint` under `[OneStoreServices]`. Replace its value with the **Kobo API Path** you copied:

   ```ini
   [OneStoreServices]
   api_endpoint=http://192.168.1.20:6060/api/kobo/your-token
   ```

6. Save the file, eject the Kobo and unplug it.

## 3. Send a book to the Kobo

1. In Grimmory, open the book's menu, choose **Add to Shelf** and check **Kobo**.
2. On the Kobo, open **My Books**, tap the sync icon and tap **Sync now**.
3. Open the book once it downloads.

## 4. Connect PageKeeper

1. In PageKeeper, open **Settings > Grimmory** and turn on the connection.
2. Enter the **Server URL** that PageKeeper can reach.
3. Enter the **Username** and **Password** for the same Grimmory account you used in step 1. Each Grimmory account has its own reading positions.
4. Leave **Shelf Name** as `Kobo`. PageKeeper puts books you add on that shelf, so they reach the Kobo at its next sync.
5. Click **Save Settings**.
6. Open **Add Book**:
   - To pair the book with an audiobook, choose **Match**, select the audiobook and the Grimmory EPUB, then click **Create Mapping**.
   - To track the ebook alone, choose **Ebook Only**, select the EPUB and click **Add eBook**.

## Switch between reading and listening

**From the Kobo to another app:** tap **Sync now** on the Kobo when you stop reading. Wait for PageKeeper's next sync, then open the other app. PageKeeper syncs every five minutes unless you change **Sync Period**.

**From another app to the Kobo:** wait for PageKeeper's next sync. Tap **Sync now** on the Kobo before you open the book.

The Kobo reports its position as a chapter and a whole-number percentage of that chapter. Expect to land near the page you left, not on the exact sentence.

## Fix common problems

| Problem | What to do |
|---|---|
| The Kobo can't sync | Open the Grimmory address on a phone using the same Wi-Fi. If it doesn't load, fix the address or port. If it does, check `api_endpoint` for typos. |
| Sync stopped after you regenerated the token | Copy the new **Kobo API Path** into `Kobo eReader.conf`. |
| A book doesn't appear | Check that it is an EPUB on the **Kobo** shelf, then tap **Sync now**. |
| The Kobo's position doesn't reach PageKeeper | Check that Grimmory shows the new **Kobo Progress**. If it does, check that PageKeeper uses the same Grimmory account. |
| PageKeeper's position doesn't reach the Kobo | Check that **Convert to KEPUB** is on and the book is smaller than **Conversion Size Limit**. If you changed either setting, remove the book from the Kobo and download it again. |
| Sync fails behind a reverse proxy | Forward the `Host`, `X-Forwarded-Host`, `X-Forwarded-Proto` and `X-Forwarded-Port` headers, and raise the header buffer size. See [Grimmory's proxy settings](https://grimmory.org/docs/integration/kobo#reverse-proxy-configuration). |

Turning off **Enable Kobo Sync** deletes the **Kobo** shelf in Grimmory. Your books stay in the library.

## Undo the setup

Connect the Kobo by USB, put your backup of `Kobo eReader.conf` back in `.kobo/Kobo`, then eject it.
