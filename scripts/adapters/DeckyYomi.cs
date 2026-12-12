// For cooperating Unity projects and mods using TextMeshPro 3.x.
// Put this component on a persistent object, separate from the message panel.
using System;
using System.Collections;
using System.Text;
using TMPro;
using UnityEngine;
using UnityEngine.Networking;

public sealed class DeckyYomi : MonoBehaviour
{
    public string steamAppId;
    public TMP_Text dialogue;

    [Serializable]
    private class Snapshot
    {
        public string state;
        public string text;
        public string utterance;
    }

    private string url;
    private string candidate = "";
    private string lastState = "cleared";
    private float changed, nextSend, nextSample;
    private int serial;
    private bool sending;

    private void OnEnable()
    {
        if (string.IsNullOrEmpty(steamAppId) || steamAppId.Length > 20 ||
            !System.Text.RegularExpressions.Regex.IsMatch(steamAppId, @"\A[0-9]+\z"))
        {
            enabled = false;
            return;
        }
        url = "http://127.0.0.1:8767/unity/" + steamAppId;
        nextSample = nextSend = 0;
    }

    private void OnDisable()
    {
        StopAllCoroutines();
        sending = false;
        candidate = "";
        lastState = "cleared";
        serial++;
    }

    private string ReadLabel()
    {
        if (dialogue == null || !dialogue.isActiveAndEnabled || dialogue.alpha <= 0 ||
            dialogue.havePropertiesChanged || dialogue.isTextOverflowing ||
            dialogue.firstVisibleCharacter != 0)
            return "";
        TMP_TextInfo info = dialogue.textInfo;
        if (info == null || info.characterCount == 0 || info.characterCount > 2048 ||
            dialogue.maxVisibleCharacters < info.characterCount ||
            dialogue.maxVisibleWords < info.wordCount || dialogue.maxVisibleLines < info.lineCount)
            return "";
        string text = dialogue.GetParsedText();
        return string.IsNullOrWhiteSpace(text) ? "" : text;
    }

    private void LateUpdate()
    {
        float now = Time.unscaledTime;
        if (now < nextSample) return;
        nextSample = now + 0.05f;
        string text = ReadLabel();
        if (text != candidate)
        {
            candidate = text;
            changed = now;
            serial++;
            nextSend = 0;
        }
        if (sending) return;
        string state = text.Length == 0 ? "cleared" : now - changed < 0.16f ? "partial" : "visible";
        if (state == lastState && (state != "visible" || now < nextSend)) return;
        lastState = state;
        nextSend = now + 0.9f;
        sending = true;
        StartCoroutine(Send(state, serial));
    }

    private IEnumerator Send(string state, int revision)
    {
        try
        {
            using (var probe = new UnityWebRequest(url, "HEAD"))
            {
                probe.timeout = 1;
                probe.redirectLimit = 0;
                yield return probe.SendWebRequest();
                if (probe.responseCode != 204 || probe.GetResponseHeader("X-Decky-Yomi") != "unity-v1" ||
                    revision != serial || (state == "visible" && ReadLabel() != candidate))
                    yield break;
            }
            var data = new Snapshot {
                state = state, text = state == "visible" ? candidate : "", utterance = revision.ToString()
            };
            using (var post = new UnityWebRequest(url, "POST"))
            {
                post.timeout = 1;
                post.redirectLimit = 0;
                post.uploadHandler = new UploadHandlerRaw(Encoding.UTF8.GetBytes(JsonUtility.ToJson(data)));
                post.SetRequestHeader("Content-Type", "application/json");
                yield return post.SendWebRequest();
            }
        }
        finally { sending = false; }
    }
}
