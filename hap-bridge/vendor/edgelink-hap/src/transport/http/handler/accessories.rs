use futures::future::{BoxFuture, FutureExt};
use hyper::{Body, Response, StatusCode, Uri};
use log::info;

use crate::{
    pointer,
    transport::http::{
        handler::{is_verified_session, unauthorized_response, JsonHandlerExt},
        json_response,
    },
    Result,
};

pub struct Accessories;

impl Accessories {
    pub fn new() -> Accessories {
        Accessories
    }
}

impl JsonHandlerExt for Accessories {
    fn handle(
        &mut self,
        _: Uri,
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
            info!("received list accessories request");
            let resp_body = accessory_database.lock().await.as_serialized_json().await?;
            // let resp_body = serde_json::to_vec(&accessory_database)?;
            json_response(resp_body, StatusCode::OK)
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
    async fn rejects_unverified_session() {
        let (controller_id, event_subscriptions, config, storage, accessory_database, event_emitter) = test_deps(None);
        let mut handler = Accessories::new();

        let resp = handler
            .handle(
                Uri::from_static("/accessories"),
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
    async fn allows_verified_session() {
        let (controller_id, event_subscriptions, config, storage, accessory_database, event_emitter) =
            test_deps(Some(Uuid::new_v4()));
        let mut handler = Accessories::new();

        let resp = handler
            .handle(
                Uri::from_static("/accessories"),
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

        assert_eq!(resp.status(), StatusCode::OK);
        let bytes = to_bytes(resp.into_body()).await.unwrap();
        let json: Value = serde_json::from_slice(&bytes).unwrap();
        assert!(json["accessories"].is_array());
    }
}
