use futures::future::{BoxFuture, FutureExt};
use hyper::{body::Buf, Body, Response, StatusCode, Uri};
use log::error;
use std::collections::HashMap;
use url::form_urlencoded;

use crate::{
    pointer,
    transport::http::{
        handler::{is_verified_session, unauthorized_response, JsonHandlerExt},
        json_response, status_response, CharacteristicResponseBody, ReadResponseObject, Status, WriteObject,
        WriteResponseObject,
    },
    Error, Result,
};

pub struct GetCharacteristics;

impl GetCharacteristics {
    pub fn new() -> Self {
        GetCharacteristics
    }
}

impl JsonHandlerExt for GetCharacteristics {
    fn handle(
        &mut self,
        uri: Uri,
        _: Body,
        controller_id: pointer::ControllerId,
        _: pointer::EventSubscriptions,
        _: pointer::Config,
        _: pointer::Storage,
        accessory_database: pointer::AccessoryDatabase,
        _: pointer::EventEmitter,
    ) -> BoxFuture<Result<Response<Body>>> {
        async move {
            if !is_verified_session(&controller_id) {
                return unauthorized_response();
            }
            if let Some(query) = uri.query() {
                let mut resp_body = CharacteristicResponseBody::<ReadResponseObject> { characteristics: Vec::new() };
                let mut some_err = false;

                let mut queries: HashMap<String, String> = HashMap::new();
                for (key, val) in form_urlencoded::parse(query.as_bytes()) {
                    queries.insert(key.into(), val.into());
                }
                let (f_meta, f_perms, f_type, f_ev) = check_flags(&queries);
                let q_id = queries.get("id").ok_or(Error::HttpStatus(StatusCode::BAD_REQUEST))?;
                let ids = q_id.split(',').collect::<Vec<&str>>();
                for id in ids {
                    let id_pair = id.split('.').collect::<Vec<&str>>();
                    if id_pair.len() != 2 {
                        return Err(Error::HttpStatus(StatusCode::BAD_REQUEST));
                    }
                    let aid = id_pair[0].parse::<u64>()?;
                    let iid = id_pair[1].parse::<u64>()?;

                    let res_object = match accessory_database
                        .lock()
                        .await
                        .read_characteristic(aid, iid, f_meta, f_perms, f_type, f_ev)
                        .await
                    {
                        Ok(mut res_object) => {
                            if res_object.status != Some(0) {
                                some_err = true;
                                res_object.value = None;
                            }
                            res_object
                        }
                        Err(e) => {
                            error!("error reading characteristic: {:?}", e);
                            some_err = true;
                            ReadResponseObject {
                                iid,
                                aid,
                                status: Some(Status::ServiceCommunicationFailure as i32),
                                ..Default::default()
                            }
                        }
                    };

                    resp_body.characteristics.push(res_object);
                }

                if some_err {
                    let res = serde_json::to_vec(&resp_body)?;
                    return json_response(res, StatusCode::MULTI_STATUS);
                }
                for ref mut r in &mut resp_body.characteristics {
                    r.status = None;
                }
                let res = serde_json::to_vec(&resp_body)?;

                json_response(res, StatusCode::OK)
            } else {
                status_response(StatusCode::BAD_REQUEST)
            }
        }
        .boxed()
    }
}

fn check_flags(flags: &HashMap<String, String>) -> (bool, bool, bool, bool) {
    let true_val = "1".to_string();
    (
        flags.get("meta") == Some(&true_val),
        flags.get("perms") == Some(&true_val),
        flags.get("type") == Some(&true_val),
        flags.get("ev") == Some(&true_val),
    )
}

pub struct UpdateCharacteristics;

impl UpdateCharacteristics {
    pub fn new() -> Self {
        UpdateCharacteristics {}
    }
}

impl JsonHandlerExt for UpdateCharacteristics {
    fn handle(
        &mut self,
        _: Uri,
        body: Body,
        controller_id: pointer::ControllerId,
        event_subscriptions: pointer::EventSubscriptions,
        _: pointer::Config,
        _: pointer::Storage,
        accessories: pointer::AccessoryDatabase,
        _: pointer::EventEmitter,
    ) -> BoxFuture<Result<Response<Body>>> {
        async move {
            if !is_verified_session(&controller_id) {
                return unauthorized_response();
            }
            let aggregated_body = hyper::body::aggregate(body).await?;

            let write_body: CharacteristicResponseBody<WriteObject> = serde_json::from_slice(aggregated_body.chunk())?;
            let mut resp_body = CharacteristicResponseBody::<WriteResponseObject> { characteristics: Vec::new() };
            let mut some_err = false;
            let mut all_err = true;

            for c in write_body.characteristics {
                let iid = c.iid;
                let aid = c.aid;
                let res_object = match accessories.lock().await.write_characteristic(c, &event_subscriptions).await {
                    Ok(res_object) => {
                        if res_object.status != 0 {
                            some_err = true;
                        } else {
                            all_err = false;
                        }
                        res_object
                    }
                    Err(e) => {
                        error!("error updating characteristic: {:?}", e);
                        some_err = true;
                        WriteResponseObject { iid, aid, status: Status::ServiceCommunicationFailure as i32 }
                    }
                };

                resp_body.characteristics.push(res_object);
            }

            if all_err {
                let res = serde_json::to_vec(&resp_body)?;
                json_response(res, StatusCode::BAD_REQUEST)
            } else if some_err {
                let res = serde_json::to_vec(&resp_body)?;
                json_response(res, StatusCode::MULTI_STATUS)
            } else {
                status_response(StatusCode::NO_CONTENT)
            }
        }
        .boxed()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::transport::http::handler::test_util::test_deps;
    use hyper::body::to_bytes;
    use serde_json::Value;
    use uuid::Uuid;

    #[tokio::test]
    async fn get_characteristics_rejects_unverified_session() {
        let (controller_id, event_subscriptions, config, storage, accessory_database, event_emitter) = test_deps(None);
        let mut handler = GetCharacteristics::new();

        let resp = handler
            .handle(
                Uri::from_static("/characteristics?id=1.1"),
                Body::empty(),
                controller_id,
                event_subscriptions,
                config,
                storage,
                accessory_database,
                event_emitter,
            )
            .await
            .expect("handler returned Err");

        assert_eq!(resp.status().as_u16(), 470);
        let bytes = to_bytes(resp.into_body()).await.unwrap();
        let json: Value = serde_json::from_slice(&bytes).unwrap();
        assert_eq!(json["status"], -70401);
    }

    #[tokio::test]
    async fn get_characteristics_allows_verified_session() {
        let (controller_id, event_subscriptions, config, storage, accessory_database, event_emitter) =
            test_deps(Some(Uuid::new_v4()));
        let mut handler = GetCharacteristics::new();

        let resp = handler
            .handle(
                Uri::from_static("/characteristics?id=1.1"),
                Body::empty(),
                controller_id,
                event_subscriptions,
                config,
                storage,
                accessory_database,
                event_emitter,
            )
            .await
            .expect("handler returned Err");

        assert_ne!(resp.status().as_u16(), 470);
        assert_eq!(resp.status(), StatusCode::OK);
    }

    #[tokio::test]
    async fn update_characteristics_rejects_unverified_session() {
        let (controller_id, event_subscriptions, config, storage, accessory_database, event_emitter) = test_deps(None);
        let mut handler = UpdateCharacteristics::new();

        let resp = handler
            .handle(
                Uri::from_static("/characteristics"),
                Body::from(r#"{"characteristics":[{"aid":1,"iid":1,"value":true}]}"#),
                controller_id,
                event_subscriptions,
                config,
                storage,
                accessory_database,
                event_emitter,
            )
            .await
            .expect("handler returned Err");

        assert_eq!(resp.status().as_u16(), 470);
        let bytes = to_bytes(resp.into_body()).await.unwrap();
        let json: Value = serde_json::from_slice(&bytes).unwrap();
        assert_eq!(json["status"], -70401);
    }

    #[tokio::test]
    async fn update_characteristics_allows_verified_session() {
        let (controller_id, event_subscriptions, config, storage, accessory_database, event_emitter) =
            test_deps(Some(Uuid::new_v4()));
        let mut handler = UpdateCharacteristics::new();

        let resp = handler
            .handle(
                Uri::from_static("/characteristics"),
                Body::from(r#"{"characteristics":[{"aid":1,"iid":1,"value":true}]}"#),
                controller_id,
                event_subscriptions,
                config,
                storage,
                accessory_database,
                event_emitter,
            )
            .await
            .expect("handler returned Err");

        assert_ne!(resp.status().as_u16(), 470);
        assert_eq!(resp.status(), StatusCode::NO_CONTENT);
    }
}
